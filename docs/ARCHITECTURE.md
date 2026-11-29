# Architecture and contributor guide

`core/` contains pure Python calculations and parsers. `services/` implements
versioned settings and serial transport; neither requires Qt. `ui/` contains
PySide6 widgets and delegates computation to those layers. `app.py` composes
the ten workspaces and connects serial RX to the protocol page.

Long operations use `TaskPanel`: QRunnable executes a callable accepting a
progress callback and `threading.Event`; QObject signals deliver results/errors
to GUI-thread slots. Tasks cooperatively check cancellation before atomic
commit. Page inputs are disabled until completion so a worker cannot read a
document while the GUI mutates it. Closing cancels active tasks and requires
their completion before destroying widgets. Serial uses a separate bounded
command queue, bounded display records and a dedicated I/O thread.
Each task panel owns its pool and retains its runnable until the pool returns.
Qt object cycles are collected on the GUI thread at task boundaries; automatic
cyclic collection is paused while tasks run and its prior state is restored
afterward. This avoids worker-thread allocations releasing GUI wrappers.

`core/files.py` owns validated half-open ranges and atomic output files. A new
output is committed with an exclusive hard link, avoiding concurrent overwrite;
confirmed replacement uses `os.replace`. Both operate in the destination
directory, so cross-volume rename is avoided. Temporary files are removed on
failure. Filesystems must support these local operations; failures are surfaced.

The CRC recurrence keeps a canonical MSB-oriented register. RefIn reflects
input bytes; RefOut reflects only the final register. Tests use independent
bit recurrences and public `123456789` vectors as well as `zlib.crc32`.
Register writes retain an explicit mask and separate field encoding; an absent
original never becomes a fabricated full hardware value.

Editable configurations use a shared strict JSON reader: bounded UTF-8 size and
nesting, unique keys, finite numbers and valid Unicode scalars. Settings are
validated before replacement; invalid saved workspace schemas enter the same
explicit backup-and-recover flow as damaged JSON. Flash's table and JSON editor
retain raw input and track the last edited source, so invalid edits cannot make
an operation silently use a stale model.

ELF exports use PT_LOAD `p_filesz` and explicitly selected physical/virtual
addresses. `p_memsz` and SHT_NOBITS are memory metadata. Binary files use
chunked reads and sparse in-memory edits. Comparisons aggregate runs with a
bounded interval list and report truncation. Logs preserve byte offsets so
matching full records can be exported without retaining the input in memory.
HEX records are streamed into bounded contiguous chunks. ELF table counts,
string sizes and compressed output are checked before materializing metadata;
see [firmware budgets](FIRMWARE_LIMITS.md). Conversion verifies the parsed source
version before writing and again before committing its output.

Protocol delimiter scanning uses incremental KMP state. The list API rolls back
on resource-budget failures; the iterator API supports bounded streaming and
cancellation. Offline GUI previews have separate frame/text budgets. A live
parsing error stops that parser visibly while the independent serial service
continues receiving and recording when enabled. See [protocol budgets](PROTOCOL_LIMITS.md).

Log following retains an open descriptor, observes file identity and drains the
old generation before opening its replacement. Partial lines and per-generation
encoding state survive polling boundaries. Bounded anchors detect truncation or
regrowth; polling cannot recover generations created and deleted between polls.
The highlighting delegate paints bounded plain text with exact UTF-16 spans;
the model preview and raw-record export retain their separate size policies.

Tests create fixtures in temporary directories, including ELF32/64 images,
HEX records and synthetic serial backends. No proprietary firmware is shipped.
Use the commands in README and keep separate line/branch coverage gates.
`benchmarks/large_files.py` records real file sizes, elapsed times and sampled
process RSS. OS cache is not purged; do not generalize warm-cache results to
slow storage or randomly different files.

Builds are native per platform using PyInstaller. Keep the shared Qt runtime
replaceable and include dependency license files. GitHub Actions uploads build
artifacts only. Developers must not push or publish a release without authorization.
