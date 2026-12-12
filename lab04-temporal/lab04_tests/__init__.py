"""Пакет тестов Lab 04.

Каталог назван `lab04_tests`, а **не** `tests`, намеренно. План предлагал
`tests/__init__.py`, чтобы избежать граблей Lab 03 с дублированием `conftest`, но
при общем `mypy_path` это сталкивается с уже существующим пакетом `tests` в
Lab 03 (`Duplicate module named "tests"`). Уникальное имя пакета убирает коллизию
и позволяет mypy/pyright реально проверять тесты Lab 04.
"""

from __future__ import annotations

__all__: list[str] = []
