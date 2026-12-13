"""The Lab 04 test package.

The directory is named `lab04_tests`, deliberately **not** `tests`. A `tests/__init__.py` was
considered to avoid the Lab 03 `conftest` duplication pitfall, but with a shared `mypy_path`
it collides with the existing `tests` package in Lab 03 (`Duplicate module named "tests"`).
A unique package name removes the collision and lets mypy/pyright really check the Lab 04
tests.
"""

from __future__ import annotations

__all__: list[str] = []
