"""Activity Lab 04 (M2 ингест + M3 отчёты): весь I/O вне sandbox Workflow.

Границы Temporal соблюдены: Workflow (`workflows.py`) только координирует, а вся
работа с LLM/ES/файловой системой — здесь.

**Task 1 (`ingest_activity`):**

1. разрешает папку входа внутри `workspace` (`safe_path`);
2. **организует** готовые файлы из `workspace/input/` в корпус `workspace/data/`
   (детерминированное перемещение; имена сохраняются, конфликт → суффикс `-N`);
3. запускает ingestion Lab 03 (`anlp_nav.ingest.run_ingestion`) с
   `settings=settings_for_lab("lab04-temporal")` и `thread_id=f"ingest:{batch_id}"`;
4. обновляет **статус обработки** в Lab 01-совместимом `catalog.json`
   (`anlp_agent.catalog.Catalog`) — `indexed`/`error` (ТЗ:493);
5. **в конце** ставит durable-ключ `ingest:<batch_id>` в `StateStore` (общий
   `task_id = "lab04-temporal"`, что и читает детектор M1). Ключ после успеха, а не
   до: падение run не теряет файл — детектор снова увидит его (rescan-on-restart).

**Task 2 (отчёты):**

- `freeze_scope_activity` — заморозить список `document_id` из L0 (`anlp_l0`);
- `analyze_activity` — обойти L1 всех документов scope главным агентом Lab 03 в
  харнессе Lab 02, собрать markdown-отчёт по темам и **записать черновик в файл**;
  в Temporal history уходит только лёгкий `ReportDraft` (границы payload);
- `publish_report_activity` — опубликовать отчёт (файл + `anlp_l0_reports` +
  `_reports/index.json`) и **после** этого поставить durable-ключ `report:<period>`.

Activity **идемпотентны**: `document_id`/`fragment_id` стабильны, запись в ES идёт по
стабильным `_id`, публикация отчёта — по `report_id=sha1(period)`, поэтому повторный
запуск перезаписывает те же записи, а не плодит дубли. Периодический
`activity.heartbeat()` держит `heartbeat_timeout` живым, чтобы рестарт Worker'а
демонстрировался быстро (без ожидания `start_to_close_timeout`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from beartype import beartype
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from temporalio import activity
from anlp_agent.catalog import Catalog
from anlp_core.paths import relative_to_root, safe_path
from anlp_core.schemas import IndexingStatus
from anlp_core.trace import Tracer
from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import token_from_deadline
from anlp_harness.checkpoints import open_checkpointer
from anlp_harness.config import harness_settings
from anlp_harness.harness import build_harness, default_limits
from anlp_harness.state import StateStore
from anlp_nav.config import nav_settings
from anlp_nav.es_backend import elastic_backend
from anlp_nav.ingest import run_ingestion
from anlp_nav.levels import iter_corpus_files
from anlp_nav.search_tools import build_search_tools
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import (
    ANALYZE_ACTIVITY_NAME,
    FREEZE_SCOPE_ACTIVITY_NAME,
    INGEST_ACTIVITY_NAME,
    PUBLISH_REPORT_ACTIVITY_NAME,
    AnalyzeRequest,
    IngestRequest,
    IngestStatus,
    IngestSummary,
    ReportDraft,
    ReportRef,
    ReportRequest,
    ReportScope,
    ReportStatus,
    ingest_batch_key,
    report_period_key,
)
from anlp_temporal.detect import STATE_TASK_ID, iter_input_files
from anlp_temporal.prompt import report_user_message, topic_review_prompt
from anlp_temporal.reports import (
    ReportIndexClient,
    freeze_scope,
    publish_report,
    report_id_for,
)


@dataclass(frozen=True)
class IngestOutcome:
    """Итог ингеста батча (внутренний, до упаковки в `IngestSummary`)."""

    documents: int
    fragments: int
    status: IngestStatus


# Тип runner'а ингеста: позволяет подменить тяжёлую часть в детерминированных тестах
# (Workflow/Activity проверяются без LLM/ES).
IngestRunner = Callable[[TemporalSettings, str, str], Awaitable[IngestOutcome]]


@beartype
def resolve_folder(settings: TemporalSettings, folder: str) -> Path:
    """Разрешить папку входа внутри `workspace` (защита от побега пути)."""
    return safe_path(settings.workspace_root, folder, must_exist=True)


@beartype
def unique_target(data_dir: Path, name: str) -> Path:
    """Свободный путь в корпусе: имя сохраняется, конфликт → суффикс `-N`."""
    target = data_dir / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 1
    while True:
        candidate = data_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


@beartype
def organize_files(input_dir: Path, data_dir: Path) -> list[str]:
    """Переместить готовые файлы из `input` в корпус `data`; вернуть их пути.

    Перемещение идемпотентно: после успешного ингеста `input` пуст, повторный вызов
    ничего не делает. Уже организованный корпус Lab 03 `ingest_folder` переиндексирует
    идемпотентно (стабильные `document_id`).
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for path in iter_input_files(input_dir):
        target = unique_target(data_dir, path.name)
        path.replace(target)
        moved.append(relative_to_root(data_dir, target))
    return moved


@beartype
def register_corpus(settings: TemporalSettings, *, status: IndexingStatus) -> int:
    """Зарегистрировать файлы корпуса в каталоге Lab 01 со статусом обработки.

    Идемпотентно: `Catalog.register` ищет запись по текущему пути и сохраняет
    `document_id`, поэтому повторный вызов не создаёт дублей и не меняет ID.
    """
    data_dir = settings.data_dir
    catalog = Catalog(root_override=settings.workspace_root)
    count = 0
    # `_reports/` — служебная папка отчётов: в каталог корпуса не регистрируется.
    for path in iter_corpus_files(data_dir, exclude_dirs=(settings.reports_dir,)):
        relative = relative_to_root(data_dir, path)
        parts = Path(relative).parts
        category = parts[0] if len(parts) > 1 else "root"
        catalog.register(path, title=Path(relative).stem, category=category, status=status)
        count += 1
    return count


@beartype
def open_state_store(settings: TemporalSettings) -> StateStore:
    """Открыть общий `StateStore` лабы (durable-ключи ингеста)."""
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    return StateStore(settings.base.runtime_dir / "task_state.sqlite")


@beartype
def open_tracer(settings: TemporalSettings, batch_id: str, *, prefix: str = "ingest") -> Tracer:
    """Трейсер прогона (`traces/<prefix>-<label>-<run_id>.jsonl`).

    `prefix` — `ingest` для батча авто-ингеста, `report` для анализа тем.
    """
    traces_dir = settings.base.traces_dir
    traces_dir.mkdir(parents=True, exist_ok=True)
    return Tracer(traces_dir, label=f"{prefix}-{batch_id}")


@beartype
async def run_ingest(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """Ингест батча: организовать → Lab 03 ingestion → статус → durable-ключ.

    Порядок важен: ключ ставится **последним** (после записи L0/L1/L2 и статуса).
    При ошибке каталог получает статус `error`, ключ не ставится — файлы не потеряны.

    `run_ingestion` ждёт путь **относительно** корня workspace (внутри он зовёт
    `safe_path(root, str(folder))`), поэтому абсолютный путь туда не передаём.
    """
    input_dir = resolve_folder(settings, folder)
    relative_folder = relative_to_root(settings.workspace_root, input_dir)
    data_dir = settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    store = open_state_store(settings)
    tracer = open_tracer(settings, batch_id)
    try:
        organize_files(input_dir, data_dir)
        try:
            result = await run_ingestion(
                Path(relative_folder),
                settings.base,
                tracer=tracer,
                thread_id=f"ingest:{batch_id}",
                # Служебная папка отчётов `_reports/` не должна попадать в `anlp_l0`
                # (ТЗ Lab 04:509: отчёты исключены из входных данных анализа).
                exclude_dirs=(settings.reports_dir,),
            )
        except Exception:
            register_corpus(settings, status="error")
            raise
        status: IngestStatus = "completed" if result.documents > 0 else "partial"
        register_corpus(settings, status="indexed")
        store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch_id))
        return IngestOutcome(
            documents=result.documents, fragments=result.fragments, status=status
        )
    finally:
        store.close()


async def _default_ingest_runner(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """Runner по умолчанию: настоящий ingestion Lab 03 (LLM/ES/FS)."""
    return await run_ingest(settings, folder, batch_id)


# Текущий runner ингеста (подменяется в тестах через `set_ingest_runner`).
_ingest_runner: IngestRunner = _default_ingest_runner


@beartype
def set_ingest_runner(runner: IngestRunner | None) -> None:
    """Подменить runner ингеста (тесты: без LLM/ES) или вернуть дефолтный."""
    global _ingest_runner
    _ingest_runner = runner if runner is not None else _default_ingest_runner


@asynccontextmanager
async def _heartbeat_loop(interval: float, *details: object) -> AsyncGenerator[None, None]:
    """Периодически слать `activity.heartbeat()` во время длинной работы.

    Первый heartbeat отправляется сразу (Activity стартовала), затем — каждые
    `interval` секунд. Без этого убийство Worker'а ждало бы весь
    `start_to_close_timeout`, и рестарт демонстрировался бы невоспроизводимо долго
    (грабля из плана).
    """
    activity.heartbeat(*details)

    async def beat() -> None:
        while True:
            await asyncio.sleep(interval)
            activity.heartbeat(*details)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@activity.defn(name=INGEST_ACTIVITY_NAME)
@beartype
async def ingest_activity(request: IngestRequest) -> IngestSummary:
    """Activity ингеста: выполнить runner и вернуть сводку для Workflow.

    Настройки читаются здесь (Activity — не sandbox), поэтому Workflow остаётся
    детерминированным и импортирует только `contracts`/`temporalio`.
    """
    settings = temporal_settings()
    interval = max(request.policy.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "ingest", request.batch_id):
        outcome = await _ingest_runner(settings, request.folder, request.batch_id)
    return IngestSummary(
        documents=outcome.documents,
        fragments=outcome.fragments,
        batch_id=request.batch_id,
        status=outcome.status,
    )


# --- Task 2 (M3): заморозка scope, анализ тем, публикация отчёта ---

# Регулярка ссылок на источник в ответе агента (document_id/fragment_id) — для
# оценки покрытия по факту прочитанных документов.
_REF_RE = re.compile(r'"(document_id|fragment_id)":\s*"([^"]+)"')


@dataclass(frozen=True)
class AnalysisOutcome:
    """Итог анализа тем (внутренний, до упаковки в `ReportDraft`)."""

    report_markdown: str
    title: str
    documents_covered: int
    documents_total: int
    status: ReportStatus


# Тип runner'а анализа: позволяет подменить тяжёлую часть (LLM/ES) в тестах.
AnalyzeRunner = Callable[[TemporalSettings, str, ReportScope], Awaitable[AnalysisOutcome]]

# Тип runner'а заморозки scope: позволяет подменить чтение L0 (ES) в тестах.
FreezeRunner = Callable[[TemporalSettings], Awaitable[ReportScope]]


@beartype
def report_draft_path(settings: TemporalSettings, period: str) -> Path:
    """Путь к файлу-черновику отчёта (крупный текст вне Temporal history)."""
    return settings.reports_path / f"draft_{period}.md"


@beartype
def _last_answer(messages: Sequence[BaseMessage]) -> str:
    """Последнее содержательное сообщение ассистента (тело отчёта)."""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            content = message.content
            text = content if isinstance(content, str) else str(content)
            if text.strip():
                return text
    return ""


@beartype
def _paused(messages: Sequence[BaseMessage]) -> bool:
    """Прерван ли прогон по бюджету/отмене (маркер `[PAUSED]`)."""
    return any(
        isinstance(message, AIMessage) and "[PAUSED]" in str(message.content)
        for message in messages
    )


@beartype
async def _build_report_harness(
    settings: TemporalSettings,
    *,
    period: str,
    total: int,
    checkpointer: BaseCheckpointSaver[Any],
    tracer: Tracer,
) -> Any:
    """Собрать харнесс анализа тем с corpus-level промптом (без делегирования).

    Lab 03 `build_main_agent` использует общий `main_prompt()` («ответь на вопрос»),
    а Task 2 — это **обзор корпуса**. Поэтому собираем харнесс Lab 02 напрямую:
    поисковые инструменты Lab 03 (`build_search_tools`) + наш `topic_review_prompt`.
    Делегирование не подключаем: обзор идёт одним агентом, чтобы покрытие scope было
    наблюдаемым (а не спрятанным во вложенных прогонах).
    """
    hs = harness_settings()
    nav_cfg = nav_settings(base=settings.base)
    backend = elastic_backend(nav_cfg)
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(
        settings.base.runtime_dir / "budgets.sqlite",
        default_limits(hs),
        task_id=f"report:{period}",
    )
    token = token_from_deadline(hs.task_deadline_seconds)
    tools = build_search_tools(backend, nav_cfg)
    return await build_harness(
        settings=settings.base,
        harness=hs,
        checkpointer=checkpointer,
        tracer=tracer,
        include_mcp=False,
        token=token,
        ledger=ledger,
        task_id=f"report:{period}",
        extra_tools=tools,
        system_prompt=topic_review_prompt(period=period, documents_total=total),
    )


@beartype
def coverage_from_trace(tracer: Tracer) -> set[str]:
    """`document_id`, прочитанные инструментами, — из JSONL-трейса прогона.

    Читаем `tool_result`-события трейса: в финальных сообщениях ссылки теряются из-за
    компактификации, а трейс фиксирует каждый результат инструмента.
    """
    found: set[str] = set()
    if not tracer.path.exists():
        return found
    for line in tracer.path.read_text(encoding="utf-8").splitlines():
        try:
            parsed: object = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        record = cast("dict[str, object]", parsed)
        if record.get("kind") != "tool_result":
            continue
        text = str(record.get("result", ""))
        for kind, value in _REF_RE.findall(text):
            if kind == "document_id":
                found.add(value)
    return found


@beartype
async def run_analysis(
    settings: TemporalSettings, period: str, scope: ReportScope
) -> AnalysisOutcome:
    """Анализ тем: агент обходит L1/L2 scope корпуса и собирает markdown-отчёт.

    Scope заморожен (список `document_id`), поэтому даже если корпус вырос, анализ
    читает тот же набор. Тяжёлая сборка (ES-бэкенд, харнесс, чекпоинтер) — здесь;
    Workflow остаётся детерминированным. Покрытие оценивается по фактически
    прочитанным инструментами `document_id` (из трейса, а не из финальных сообщений —
    их сворачивает компактификация); непрочитанное и `[PAUSED]` дают `partial`.
    """
    total = len(scope.document_ids)
    tracer = open_tracer(settings, period, prefix="report")
    async with open_checkpointer(settings.base.runtime_dir) as saver:
        harness = await _build_report_harness(
            settings, period=period, total=total, checkpointer=saver, tracer=tracer
        )
        message = report_user_message(period=period, documents_total=total)
        result = await harness.run_turn(message, thread_id=f"report:{period}")
    raw_messages = result.get("messages", [])
    messages: list[BaseMessage] = (
        cast("list[BaseMessage]", raw_messages) if isinstance(raw_messages, list) else []
    )
    read_ids = coverage_from_trace(tracer)
    markdown = _last_answer(messages)
    covered = len(read_ids & set(scope.document_ids))
    status: ReportStatus = (
        "partial" if _paused(messages) or not markdown or covered < total else "completed"
    )
    return AnalysisOutcome(
        report_markdown=markdown,
        title=f"Темы корпуса ({period})",
        documents_covered=covered,
        documents_total=total,
        status=status,
    )


async def _default_analyze_runner(
    settings: TemporalSettings, period: str, scope: ReportScope
) -> AnalysisOutcome:
    """Runner по умолчанию: настоящий анализ тем (LLM/ES)."""
    return await run_analysis(settings, period, scope)


# Текущий runner анализа (подменяется в тестах через `set_analyze_runner`).
_analyze_runner: AnalyzeRunner = _default_analyze_runner


@beartype
def set_analyze_runner(runner: AnalyzeRunner | None) -> None:
    """Подменить runner анализа тем (тесты: без LLM/ES) или вернуть дефолтный."""
    global _analyze_runner
    _analyze_runner = runner if runner is not None else _default_analyze_runner


async def _default_freeze_runner(settings: TemporalSettings) -> ReportScope:
    """Runner по умолчанию: настоящая заморозка scope (чтение L0 из ES)."""
    return freeze_scope(settings)


# Текущий runner заморозки scope (подменяется в тестах через `set_freeze_runner`).
_freeze_runner: FreezeRunner = _default_freeze_runner


@beartype
def set_freeze_runner(runner: FreezeRunner | None) -> None:
    """Подменить runner заморозки scope (тесты: без ES) или вернуть дефолтный."""
    global _freeze_runner
    _freeze_runner = runner if runner is not None else _default_freeze_runner


# Клиент индекса отчётов (по умолчанию берётся из `anlp_core.es`; тесты подменяют).
_report_index_client: ReportIndexClient | None = None


@beartype
def set_report_index_client(client: ReportIndexClient | None) -> None:
    """Подменить ES-клиент публикации отчётов (тесты: без ES) или вернуть дефолтный."""
    global _report_index_client
    _report_index_client = client


@beartype
def should_fail_once(settings: TemporalSettings, period: str) -> bool:
    """Первый ли это запуск анализа для периода при включённом `LAB04_FAIL_ANALYZE_ONCE`.

    Воспроизводимый трейс failure/retry (ТЗ:524): Activity анализа падает один раз,
    затем проходит. Счётчик попыток — durable-ключ `analyze-fail:<period>` в
    `StateStore` (переживает рестарт). Возвращает `True` один раз на период.
    """
    if not settings.fail_analyze_once:
        return False
    store = open_state_store(settings)
    try:
        first = not store.has_operation(STATE_TASK_ID, f"analyze-fail:{period}")
        if first:
            store.mark_operation(STATE_TASK_ID, f"analyze-fail:{period}")
        return first
    finally:
        store.close()


@activity.defn(name=FREEZE_SCOPE_ACTIVITY_NAME)
@beartype
async def freeze_scope_activity(period: str) -> ReportScope:
    """Activity заморозки scope: отсортированные `document_id` из L0 (`anlp_l0`)."""
    settings = temporal_settings()
    interval = max(settings.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "freeze_scope", period):
        return await _freeze_runner(settings)


@activity.defn(name=ANALYZE_ACTIVITY_NAME)
@beartype
async def analyze_activity(request: AnalyzeRequest) -> ReportDraft:
    """Activity анализа тем: runner собирает отчёт, черновик пишется в файл.

    Возвращает лёгкий `ReportDraft` (путь к черновику), а не текст — крупный отчёт не
    идёт в Temporal history (границы payload). Периодический heartbeat держит
    `heartbeat_timeout` живым.
    """
    settings = temporal_settings()
    if should_fail_once(settings, request.period):
        raise RuntimeError(f"LAB04_FAIL_ANALYZE_ONCE: анализ {request.period} падает один раз")
    interval = max(request.policy.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "analyze", request.period):
        outcome = await _analyze_runner(settings, request.period, request.scope)
    draft_path = report_draft_path(settings, request.period)
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    draft_path.write_text(outcome.report_markdown, encoding="utf-8")
    return ReportDraft(
        report_id=report_id_for(request.period),
        period=request.period,
        title=outcome.title,
        draft_path=relative_to_root(settings.data_dir, draft_path),
        corpus_hash=request.scope.corpus_hash,
        documents_covered=outcome.documents_covered,
        documents_total=outcome.documents_total,
        status=outcome.status,
    )


@activity.defn(name=PUBLISH_REPORT_ACTIVITY_NAME)
@beartype
async def publish_report_activity(request: ReportRequest, draft: ReportDraft) -> ReportRef:
    """Activity публикации отчёта: файл + `anlp_l0_reports` + `index.json` + ключ.

    Текст берётся из файла-черновика (`draft.draft_path`). Durable-ключ
    `report:<period>` ставится **после** успешной публикации: повторный запуск не
    создаст второй отчёт, а упавший — не потеряет (rescan/retry переиграет).
    """
    settings = temporal_settings()
    draft_file = settings.data_dir / draft.draft_path
    markdown = draft_file.read_text(encoding="utf-8")
    ref = publish_report(
        settings,
        period=request.period,
        title=draft.title,
        markdown=markdown,
        corpus_hash=draft.corpus_hash,
        documents_covered=draft.documents_covered,
        documents_total=draft.documents_total,
        status=draft.status,
        client=_report_index_client,
    )
    store = open_state_store(settings)
    try:
        store.mark_operation(STATE_TASK_ID, report_period_key(request.period))
    finally:
        store.close()
    return ref


__all__ = [
    "AnalysisOutcome",
    "AnalyzeRunner",
    "IngestOutcome",
    "IngestRunner",
    "analyze_activity",
    "coverage_from_trace",
    "freeze_scope_activity",
    "ingest_activity",
    "open_state_store",
    "open_tracer",
    "organize_files",
    "publish_report_activity",
    "register_corpus",
    "report_draft_path",
    "resolve_folder",
    "run_analysis",
    "run_ingest",
    "set_analyze_runner",
    "set_freeze_runner",
    "set_ingest_runner",
    "set_report_index_client",
    "should_fail_once",
    "unique_target",
]
