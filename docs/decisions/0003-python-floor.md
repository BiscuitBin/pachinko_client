# 0003: Python 3.11 floor and 3.15 development default

## Status

Accepted

## Context

`pachinko-client` is installed into user and contributor environments across Linux and macOS. The minimum supported Python version must cover widely deployed runtimes while giving `anyio` and the library access to modern standard-library features (`tomllib`, `hashlib.file_digest`, `ExceptionGroup`) without backports. At the same time, local development should exercise the newest stable CPython release.

## Decision

- Declare `requires-python = ">=3.11"` in `pyproject.toml`.
- Enforce Python 3.11 compatibility statically via `target-version = "py311"` in `ruff.toml` and `python_version = 3.11` in `mypy.ini`.
- Set `.python-version` to `3.15` so `uv` defaults local development to Python 3.15, while keeping `just check` green on both Python 3.11 and 3.15.
- Raise the Python floor only deliberately by hand when older versions reach end-of-life or a required dependency drops support.

## Consequences

- Code can rely on Python 3.11 standard-library modules and `ExceptionGroup` support without compatibility shims.
- Syntax added in Python 3.12+ (such as PEP 695 `type` statements) cannot be used until the floor moves; `ruff` and `mypy` catch accidental use locally.
- Because every development tool supports Python 3.11+, the same `just check` gate runs identically on both Python 3.11 and 3.15 without split dependency groups.
