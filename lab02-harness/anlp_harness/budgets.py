"""Бюджеты задачи: резерв до вызова, реконсиляция по факту, персист в SQLite.

Гарантии (ТЗ Lab 02, раздел «Total budget»):
- **резерв до вызова** (`reserve`): не стартуем вызов, который не влезает;
- **реконсиляция после** (`reconcile`): заменяем резерв фактическим расходом
  из `usage_metadata`;
- **персист в SQLite**: рестарт процесса не сбрасывает накопленный расход;
- **подъём лимитов** (`raise_limits`): CLI `limits` явно поднимает лимит, но
  накопленный расход сохраняется.

Виды расхода: `llm_input_tokens`, `llm_output_tokens`, `steps`, `tool_calls`,
`web_searches`, `web_fetches`, `compactions`.

Модель данных — три таблицы: `usage` (фактический расход), `reserved` (активные
резервы) и `limits` (лимит по видам). Остаток = лимит − расход − резерв. Резерв
делается до вызова, `reconcile` снимает резерв и записывает факт. `charge` — атомарная
операция «резерв+факт» для счётчиков (шаги, tool calls, веб).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Literal

from beartype import beartype

# Виды расхода.
BudgetKind = Literal[
    "llm_input_tokens",
    "llm_output_tokens",
    "steps",
    "tool_calls",
    "web_searches",
    "web_fetches",
    "compactions",
]

BUDGET_KINDS: tuple[BudgetKind, ...] = (
    "llm_input_tokens",
    "llm_output_tokens",
    "steps",
    "tool_calls",
    "web_searches",
    "web_fetches",
    "compactions",
)


class BudgetLedger:
    """Персистентный учёт бюджета задачи в SQLite.

    Экземпляр привязан к одному SQLite-файлу и `task_id`. Расход, резервы и лимиты
    хранятся отдельно и не сбрасываются при пересоздании объекта (рестарт процесса).
    """

    def __init__(
        self,
        db_path: Path,
        limits: dict[BudgetKind, int],
        *,
        task_id: str = "default",
    ) -> None:
        self.db_path = db_path
        self.task_id = task_id
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: узлы графа LangGraph исполняются в рабочем потоке,
        # а ledger создаётся в главном. isolation_level=None (autocommit) убирает
        # общую транзакцию: параллельные операции пишут по одному statement.
        self._conn = sqlite3.connect(
            str(db_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()
        self._seed_limits(limits)

    def _init_schema(self) -> None:
        """Создать таблицы расхода, резервов и лимитов (идемпотентно)."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usage (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                spent INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reserved (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS limits (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                limit_value INTEGER NOT NULL,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.commit()

    def _seed_limits(self, limits: dict[BudgetKind, int]) -> None:
        """Записать лимиты, если их ещё нет (существующие НЕ перезаписываем)."""
        for kind, value in limits.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO limits(task_id, kind, limit_value) VALUES (?, ?, ?)",
                (self.task_id, kind, int(value)),
            )
        self._conn.commit()

    # --- чтение ---

    @beartype
    def spent(self, kind: BudgetKind) -> int:
        """Фактически израсходовано по виду (без активных резервов)."""
        row = self._conn.execute(
            "SELECT spent FROM usage WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def reserved(self, kind: BudgetKind) -> int:
        """Сумма активных резервов по виду."""
        row = self._conn.execute(
            "SELECT amount FROM reserved WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def limit(self, kind: BudgetKind) -> int:
        """Текущий лимит по виду."""
        row = self._conn.execute(
            "SELECT limit_value FROM limits WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def remaining(self, kind: BudgetKind) -> int:
        """Остаток по виду: лимит − расход − резерв."""
        return self.limit(kind) - self.spent(kind) - self.reserved(kind)

    @beartype
    def snapshot(self) -> dict[str, dict[str, int]]:
        """Срез бюджета: для каждого вида — лимит, расход, резерв и остаток."""
        result: dict[str, dict[str, int]] = {}
        for kind in BUDGET_KINDS:
            result[kind] = {
                "limit": self.limit(kind),
                "spent": self.spent(kind),
                "reserved": self.reserved(kind),
                "remaining": self.remaining(kind),
            }
        return result

    # --- запись ---

    @beartype
    def reserve(self, kind: BudgetKind, amount: int) -> bool:
        """Зарезервировать `amount` до вызова. `False`, если не влезает."""
        if amount < 0:
            raise ValueError("amount не может быть отрицательным")
        if amount == 0:
            return True
        if self.remaining(kind) < amount:
            return False
        self._set_reserved(kind, self.reserved(kind) + amount)
        return True

    @beartype
    def reconcile(self, kind: BudgetKind, actual: int) -> None:
        """Снять резерв по виду и записать фактический расход из `usage_metadata`."""
        if actual < 0:
            raise ValueError("actual не может быть отрицательным")
        self._set_reserved(kind, 0)
        self._add_spent(kind, actual)

    @beartype
    def charge(self, kind: BudgetKind, amount: int = 1) -> bool:
        """Атомарно списать `amount` (для счётчиков). `False`, если не влезает."""
        if amount < 0:
            raise ValueError("amount не может быть отрицательным")
        if self.remaining(kind) < amount:
            return False
        self._add_spent(kind, amount)
        return True

    def _add_spent(self, kind: BudgetKind, delta: int) -> None:
        """Добавить расход по виду и зафиксировать транзакцию."""
        self._conn.execute(
            """
            INSERT INTO usage(task_id, kind, spent) VALUES (?, ?, ?)
            ON CONFLICT(task_id, kind) DO UPDATE SET spent = spent + excluded.spent
            """,
            (self.task_id, kind, delta),
        )
        self._conn.commit()

    def _set_reserved(self, kind: BudgetKind, amount: int) -> None:
        """Установить величину активного резерва по виду."""
        self._conn.execute(
            """
            INSERT INTO reserved(task_id, kind, amount) VALUES (?, ?, ?)
            ON CONFLICT(task_id, kind) DO UPDATE SET amount = excluded.amount
            """,
            (self.task_id, kind, amount),
        )
        self._conn.commit()

    @beartype
    def raise_limits(self, new_limits: dict[BudgetKind, int]) -> dict[str, dict[str, int]]:
        """Явно поднять лимиты (CLI `limits`), НЕ сбрасывая накопленный расход.

        Лимит можно только поднять: попытка снизить игнорируется, чтобы случайно
        не «потерять» уже израсходованное.
        """
        for kind, value in new_limits.items():
            if int(value) > self.limit(kind):
                self._conn.execute(
                    """
                    INSERT INTO limits(task_id, kind, limit_value) VALUES (?, ?, ?)
                    ON CONFLICT(task_id, kind) DO UPDATE SET limit_value = excluded.limit_value
                    """,
                    (self.task_id, kind, int(value)),
                )
        self._conn.commit()
        return self.snapshot()

    @beartype
    def close(self) -> None:
        """Закрыть соединение с SQLite."""
        self._conn.close()
