# Embedded Toolkit

An offline desktop engineering toolkit built with Python 3.12 and PySide6.
Chinese is the default language; English and light/dark/system themes are available.
No account, telemetry, remote service, or hardware flashing is included.

[简体中文](README.zh-CN.md) · [User guide](docs/USER_GUIDE.md) ·
[Validation and limitations](docs/VALIDATION.md) · [Requirements matrix](docs/REQUIREMENTS.md)

Version **0.1.0** is an initial functional implementation, not a claim that every
v1.0 acceptance condition has been certified. Read the validation report before
relying on a hardware, platform, or performance claim.

## Run from source

Windows 10/11 x64 or Ubuntu 22.04/24.04, with Python 3.12:

```shell
uv sync --locked --extra dev --python 3.12
uv run --no-sync embedded-toolkit
```

Alternatively, `python -m pip install -e ".[dev]"` followed by
`python -m embedded_toolkit`. Linux needs Qt system libraries, for example
`sudo apt install libegl1 libopengl0 libxkbcommon0 libdbus-1-3 libxkbcommon-x11-0
libxcb-cursor0 libxcb-icccm4 libxcb-util1 libxcb-image0 libxcb-keysyms1
libxcb-render-util0 libxcb-shape0 libxcb-xkb1` (one shell command).

For a portable distribution, extract the entire ZIP and start
`EmbeddedToolkit/EmbeddedToolkit.exe` (Windows) or `EmbeddedToolkit/EmbeddedToolkit`
(Linux). Keep `_internal/` beside the executable.

## Tools

| Workspace | Functional scope |
| --- | --- |
| Serial terminal | Local ports, explicit `loop://` test backend, independent I/O thread, text/HEX, periodic/file send, commands, raw RX recording, reconnect |
| Register editor | 8/16/32/64-bit editing, fields/templates, batch expressions, overlap rejection, C output and special-access safeguards |
| Firmware analysis | BIN/Intel HEX/ELF32/64, streaming HEX, bounded ELF tables/decompression, hashes, sections/symbols, explicit addresses, sparse conversions and NOBITS handling |
| Binary tools | Paged views, edits/fill/undo/redo, searches, chunked offset/address comparisons and reports |
| CRC/checksums | Named standard variants, custom reflected/non-reflected CRCs, sums and hashes, streaming file ranges |
| Data conversion | Integer representations, byte order, text/HEX/Base64, IEEE 754, bit operations, arrays and units |
| Flash layout | Partition table and synchronized JSON, invalid-edit preservation, existing JSON compatibility, four examples, proportional map, validation, transactional merge, readback and hashes |
| Protocol analysis | Fixed/length/delimiter frames, bounded stream parser, configurable fields/checksums, serial integration, Modbus response example |
| Log analysis | Paged text, keyword/regex/time/level filters, exact substring highlighting, statistics, full matching-record export, partial-line following and rename/replacement tracking |

Flash calculations use the latest edited table or JSON; invalid input remains
available and cannot silently fall back to an older layout. Log cells paint at
most 8,192 characters with a preview marker. Copying selected records uses the
retained model preview (up to 256 KiB of source bytes per record); export matching
records for their complete original bytes. Following retains partial appended
lines until completion and drains an old file before switching to its replacement.
Files that appear and disappear entirely between polls cannot be recovered.

Firmware parsing has explicit input, table, name and decompression budgets,
separate from the image-export size limit. See [firmware resource limits](docs/FIRMWARE_LIMITS.md)
and the [user guide](docs/USER_GUIDE.md) for editing, follow-mode and preview limits.

## Validate and build

```shell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest --cov --cov-report=json --cov-report=xml
uv run --no-sync python scripts/check_coverage.py coverage.json
uv run --no-sync python benchmarks/large_files.py --size-mib 1024
uv run --no-sync python scripts/build.py
```

Tests create their own data and use no private firmware or physical devices.
GitHub Actions defines Windows/Linux tests and native distribution builds.
Tag builds upload workflow artifacts; they do not publish GitHub Releases.

Settings use Qt's standard application configuration directory. Damaged settings
require explicit recovery and are retained with a `.corrupt-…` suffix. File
contents and communication data are not persisted unless the user requests it.

MIT licensed. See [third-party notices](THIRD_PARTY_NOTICES.md) and the license
files included in a portable distribution.
