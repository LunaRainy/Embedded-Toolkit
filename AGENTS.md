# Embedded Toolkit contributor instructions

- Python 3.12, PySide6; core modules must not import Qt. The application is offline.
- Separate calculations, parsers, services and GUI. Never execute user expressions.
- Validate offsets, widths, lengths and address spans. Never silently truncate integers.
- Stream large files. Background operations expose cancellation and progress.
- Preserve source files; use atomic writes and explicit overwrite confirmation in GUI.
- Add meaningful pytest tests alongside each feature. Do not weaken valid assertions.
- Run `ruff check .`, `ruff format --check .`, and `pytest` before delivery.
- Keep honest status in ROADMAP.md and docs/VALIDATION.md. Untested is not passed.
- Commit independent changes locally. Do not push or publish a release without permission.
- Do not commit environments, build products, caches or user data.
