# Changelog

## Unreleased

- Add a Flash partition table with derived end addresses, BIN association and
  bounded clipboard operations. Synchronize it with editable JSON using the
  latest edited source; retain invalid input and restore existing JSON settings.
- Follow renamed/replaced logs through retained file handles, hold partial lines
  until completion, and detect truncation. Re-detect automatic encoding for new
  file generations, including empty files whose BOM arrives later.
- Highlight exact keyword and regex substrings without HTML interpretation.
  Cap cell painting at 8,192 characters while copying retained model previews;
  full matching-record export preserves original bytes. Document polling and
  long-record limits in the user guide.
- Stream Intel HEX records into bounded chunks and validate ELF table, name,
  symbol and decompression budgets before expanding data. Reuse parsed firmware
  metadata when analyzing a file. See [firmware resource limits](docs/FIRMWARE_LIMITS.md).

## 0.1.0 — 2026-11-29

- Establish Python 3.12/PySide6 project, bilingual workspaces, themes, settings,
  background tasks, CI and portable build scripts.
- Implement register, CRC, conversion, firmware, binary and Flash tools.
- Implement serial transport, bounded frame parsing and streaming log analysis.
- Add generated-data unit/integration/GUI tests and real 1 GiB benchmarks.
- Record remaining acceptance work in docs/VALIDATION.md and docs/REQUIREMENTS.md.

No remote push, GitHub Release, real hardware flashing or proprietary data.
