"""CLI Lab 03 (каркас + ingestion/навигация/поиск прогона 2).

Команды:
- `bootstrap-es` — создать индексы L0/L1/L2 (M0/M1);
- `ingest --folder <папка>` — построить L0/L1/L2 и записать в ES (M2);
- `nav <document_id>` — структура L1 и секции L2 (M3);
- `search <level> <mode> <query>` — одна из 6 комбинаций поиска (M3).

`ask`/`chat`/`coverage`/`state`/`history`/`graph` появятся в M4–M6.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from beartype import beartype

from anlp_nav.bootstrap_es import bootstrap_indexes
from anlp_nav.config import nav_settings
from anlp_nav.ingest import ingest_folder


@beartype
def _cmd_ingest(folder: str, *, with_embeddings: bool = True) -> int:
    """Построить уровни корпуса и записать в ES.

    Относительный `folder` считается от корня лабы (как в README:
    `anlp-nav ingest --folder workspace/data`).
    """
    cfg = nav_settings()
    target = Path(folder)
    if not target.is_absolute():
        target = cfg.base.lab_root / folder
    result = ingest_folder(target, cfg, with_embeddings=with_embeddings)
    print(f"Ingestion: {result.documents} документов, {result.fragments} фрагментов L2")
    return 0


@beartype
def _cmd_nav(document_id: str) -> int:
    """Показать структуру L1 и секции L2 документа."""
    from anlp_nav.es_backend import elastic_backend

    backend = elastic_backend()
    summary = backend.get_l1(document_id)
    if summary is None:
        print(f"L1 не найден: {document_id}")
        return 1
    print(f"{summary.title} ({summary.document_id})")
    print(summary.summary)
    for section in summary.structure:
        print(f"  [{section.start_line}-{section.end_line}] {section.title} ({section.section_id})")
    return 0


@beartype
def _cmd_search(level: str, mode: str, query: str) -> int:
    """Выполнить одну из 6 комбинаций поиска и напечатать выдачу."""
    from anlp_nav.es_backend import elastic_backend

    backend = elastic_backend()
    if mode == "full-text":
        page = backend.full_text(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "grep":
        page = backend.grep(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "vector":
        page = backend.vector(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    else:
        print("mode должен быть full-text | grep | vector")
        return 1
    print(f"{mode} {level}: total={page.total}")
    for hit in page.hits:
        print(f"  {hit.hit_id} ({hit.path}:{hit.start_line}-{hit.end_line}) {hit.snippet[:80]}")
    return 0


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Собрать парсер аргументов CLI."""
    parser = argparse.ArgumentParser(prog="anlp-nav", description="Lab 03 — navigational search")
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("bootstrap-es", help="Создать индексы L0/L1/L2 (идемпотентно)")

    ingest = subparsers.add_parser("ingest", help="Построить L0/L1/L2 и записать в ES")
    ingest.add_argument("--folder", required=True, help="Папка корпуса (например workspace/data)")
    ingest.add_argument(
        "--no-embeddings", action="store_true",
        help="Не считать эмбеддинги (детерминированный прогон без сети)",
    )

    nav = subparsers.add_parser("nav", help="Структура L1 и секции L2 документа")
    nav.add_argument("document_id", help="document_id из L0")

    search = subparsers.add_parser("search", help="Одна из 6 комбинаций поиска")
    search.add_argument("level", choices=["l1", "l2"])
    search.add_argument("mode", choices=["full-text", "grep", "vector"])
    search.add_argument("query")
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
    if args.command == "ingest":
        return _cmd_ingest(str(args.folder), with_embeddings=not bool(args.no_embeddings))
    if args.command == "nav":
        return _cmd_nav(str(args.document_id))
    if args.command == "search":
        return _cmd_search(str(args.level), str(args.mode), str(args.query))
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
