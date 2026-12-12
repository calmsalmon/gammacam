# Python & Code Formatting Instructions

## 1. General Coding Principles
- **Pythonic & readable:** Follow PEP 8 and the Zen of Python. Write explicit, straightforward code; avoid clever one-liners or deeply nested comprehensions.
- **Early returns:** Use guard clauses to validate inputs and handle edge cases at the top of functions to minimize indentation.
- **Small, focused functions:** Keep functions concise and responsible for a single task.
- **Context managers:** Always use `with` statements when handling files, network connections, database sessions, or locks.
- **Pathlib over os.path:** Use `pathlib.Path` for all filesystem paths and operations instead of `os.path` string manipulation.

## 2. Type Hinting & Data Modeling
- **Strict type annotations:** Include complete type hints for all function parameters, return values, and class attributes (targeting Python 3.11+ syntax).
- **Built-in generics:** Use built-in generic types (`list[str]`, `dict[str, Any]`, `tuple[int, ...]`) and union operators (`str | None`) rather than legacy `typing` imports (`List`, `Dict`, `Optional`, `Union`).
- **Avoid `Any`:** Only use `typing.Any` when interfacing with truly dynamic untyped libraries; prefer `object`, `TypeVar`, or `Protocol` when possible.
- **Structured data:**
  - Use `@dataclass(frozen=True, slots=True)` for lightweight internal immutable data containers.
  - Use **Pydantic** (`BaseModel`) for external data validation, API schemas, and settings management.
  - Use `enum.StrEnum` or `typing.Literal` for fixed sets of string constants.

## 3. Naming Conventions (PEP 8)
- **`snake_case`:** Functions, methods, variables, module names, and package names (e.g., `fetch_user_by_id`, `user_service.py`).
- **`PascalCase`:** Classes, dataclasses, Pydantic models, exceptions, and type aliases (e.g., `UserProfile`, `PaymentProcessingError`).
- **`UPPER_SNAKE_CASE`:** Module-level constants and configuration values (e.g., `MAX_RETRY_COUNT`).
- **Private members:** Prefix internal helper functions and non-public attributes with a single leading underscore (`_parse_payload`).
- **Booleans:** Prefix boolean variables and properties with `is_`, `has_`, `can_`, or `should_`.

## 4. Imports & Structure
- **Absolute imports:** Prefer absolute imports (`from app.services.auth import verify_token`) over relative imports (`from .auth import verify_token`).
- **No wildcard imports:** Never use `from module import *`.
- **Import order (isort / Ruff standard):** Group imports cleanly with a blank line between groups, sorted alphabetically within each group:
  1. Standard library (`import json`, `from pathlib import Path`)
  2. Third-party packages (`import httpx`, `from pydantic import BaseModel`)
  3. Local application imports (`from app.models import User`)

## 5. Error Handling & Async
- **Specific exceptions:** Catch specific exception classes (`except ValueError:`), never bare `except:` or overly broad `except Exception:` unless at a top-level boundary.
- **Exception chaining:** Preserve stack traces when re-raising custom exceptions using `raise CustomError("Context") from err`.
- **No silent failures:** Never swallow exceptions with `except ...: pass` without logging or an explicit comment explaining why ignoring it is safe.
- **Mutable default arguments:** Never use mutable objects (`[]`, `{}`) as default function arguments; use `None` and initialize inside the function body.

## 6. Formatting & Style (Ruff / Black-compatible)
- **Indentation:** 4 spaces (never tabs).
- **Quotes:** Double quotes (`"`) for strings and docstrings.
- **Line length:** Wrap lines at 88 characters (Black/Ruff default).
- **Trailing commas:** Include trailing commas in multi-line lists, dicts, tuples, and function signatures to keep diffs clean.
- **F-strings:** Use f-strings (`f"User {user_id}"`) for string formatting instead of `%` formatting or `.format()`.
- **Docstrings:** Write Google-style docstrings (`"""Summary..."""`) for public modules, classes, and complex functions explaining *Args*, *Returns*, and *Raises*. Use inline `#` comments only to explain *why* non-obvious logic exists.

## 7. Cross-Platform Portability & Efficiency
- **Standard library first:** Prefer built-in modules (`pathlib`, `json`, `sqlite3`, `urllib`, `concurrent.futures`, `itertools`) over heavy third-party dependencies unless external libraries provide clear, necessary value.
- **OS-agnostic execution:**
  - Never hardcode OS-specific paths (`/tmp/...`, `C:\...`), line endings (`\r\n`), or shell commands (`rm -rf`, `dir`). Use `tempfile`, `shutil`, and `sys.executable`.
  - Explicitly pass `encoding="utf-8"` when opening or reading text files to prevent Windows/Linux locale mismatches.
  - Use `os.environ.get()` with sensible defaults rather than assuming system-specific environment variables exist.
- **Memory & streaming efficiency:**
  - Use generators, `yield`, and `itertools` instead of building large intermediate lists in memory.
  - Stream large files and HTTP responses in chunks rather than calling `.read()` or `.json()` on unbounded payloads.
  - Prefer `set` or `dict` for membership lookups ($O(1)$) instead of scanning `list` or `tuple` collections ($O(n)$).
  - Use `__slots__` or `@dataclass(slots=True)` on frequently instantiated classes to minimize memory footprint.
- **Lazy evaluation & caching:** Defer expensive imports, network clients, or heavy computations until needed, and use `functools.lru_cache` or `functools.cache` for pure, repeated lookups.

## 8. Agent Output Rules
- **No placeholders:** Always output complete, runnable code. Never leave `# TODO: implement` or `# ... rest of code` unless specifically requested.
- **Match existing conventions:** Before editing a repository, inspect `pyproject.toml`, linter configurations (Ruff, mypy, pyright), and surrounding files, and adhere to existing patterns.
