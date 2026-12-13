"""The Lab 03 test package.

A package (rather than a set of top-level modules) is deliberate: Lab 02 already has
`tests/conftest.py` and `tests/seed_corpus.py` without an `__init__.py`, and mypy complained
about duplicate modules when `mypy_path` included both test directories. With a package, the
Lab 03 modules live in the `tests.*` namespace and do not clash.
"""
