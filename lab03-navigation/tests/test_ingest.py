"""M2: детерминированное ядро ingestion — идемпотентность и валидация."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from anlp_core.config import Settings
from anlp_nav.config import CORPUS_ID, nav_settings
from anlp_nav.ingest import document_id_for, ingest_folder, new_files
from anlp_nav.levels import build_corpus_levels, validate_levels

from . import seed_corpus


class FakeIndices:
    """Заглушка `client.indices` (refresh)."""

    def __init__(self) -> None:
        self.refreshed: list[str] = []

    def refresh(self, index: str) -> None:
        self.refreshed.append(index)


class FakeES:
    """Мини-заглушка ES: хранит записи по (index, id)."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.indices = FakeIndices()

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:
        self.docs[(index, id)] = document


def _fake() -> Any:
    return cast(Any, FakeES())


def test_ingest_folder_writes_levels(tmp_path: Path) -> None:
    """ingest_folder строит и записывает L0/L1/L2 по стабильным ID."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    client = _fake()

    result = ingest_folder(data_dir, settings, client=client, with_embeddings=False)

    assert result.documents >= 40
    assert result.fragments >= 200
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    for doc in levels.l0:
        assert (settings.index_l0, doc.document_id) in client.docs
    for fragment in levels.l2:
        assert (settings.index_l2, fragment.fragment_id) in client.docs


def test_ingest_is_idempotent(tmp_path: Path) -> None:
    """Повторный ingestion неизменённого корпуса не создаёт дублей."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    client = _fake()

    ingest_folder(data_dir, settings, client=client, with_embeddings=False)
    first = len(client.docs)
    ingest_folder(data_dir, settings, client=client, with_embeddings=False)
    assert len(client.docs) == first


def test_ingest_validates_levels(tmp_path: Path) -> None:
    """После ingestion уровни проходят валидацию (ID/позиции/ссылки)."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    result = ingest_folder(data_dir, settings, client=_fake(), with_embeddings=False)
    validate_levels(result.levels)


def test_document_id_stable_across_runs(tmp_path: Path) -> None:
    """document_id детерминирован: повторный ingestion даёт тот же ID."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    first = {doc.path: doc.document_id for doc in build_corpus_levels(data_dir, CORPUS_ID).l0}
    second = {doc.path: doc.document_id for doc in build_corpus_levels(data_dir, CORPUS_ID).l0}
    assert first == second
    assert first["storage/01-replication.md"] == document_id_for("storage/01-replication.md")


def test_new_files_lists_corpus(tmp_path: Path) -> None:
    """new_files перечисляет документы корпуса."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    files = new_files(data_dir)
    assert len(files) >= 40
    assert all(path.suffix == ".md" for path in files)


def test_ingest_folder_exclude_dirs_skips_reports(tmp_path: Path) -> None:
    """`ingest_folder(exclude_dirs=...)` не пишет исключённые каталоги в ES (Lab 04)."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    reports = data_dir / "_reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "topics_2026.md").write_text("# Отчёт\n\nТема.\n", encoding="utf-8")
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    client = _fake()

    result = ingest_folder(
        data_dir, settings, client=client, with_embeddings=False, exclude_dirs=("_reports",)
    )

    assert all(doc.path != "_reports/topics_2026.md" for doc in result.levels.l0)
    report_id = document_id_for("_reports/topics_2026.md")
    assert (settings.index_l0, report_id) not in client.docs
    assert len([key for key in client.docs if key[0] == settings.index_l0]) == len(result.levels.l0)
