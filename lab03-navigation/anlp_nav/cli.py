"""CLI Lab 03 (каркас).

На прогоне 1 (M0+M1) доступна только команда `bootstrap-es` — создание индексов
L0/L1/L2. Остальные команды (`ask`/`chat`/`ingest`/`nav`/`coverage`/`state`/
`history`/`graph`) появятся в M2–M6.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from beartype import beartype

from anlp_nav.bootstrap_es import bootstrap_indexes


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Собрать парсер аргументов CLI."""
    parser = argparse.ArgumentParser(prog="anlp-nav", description="Lab 03 — navigational search")
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("bootstrap-es", help="Создать индексы L0/L1/L2 (идемпотентно)")
    return parser


@beartype
def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI. Вернуть код выхода."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "bootstrap-es":
        indexes = bootstrap_indexes()
        print(f"Индексы созданы: {indexes}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
