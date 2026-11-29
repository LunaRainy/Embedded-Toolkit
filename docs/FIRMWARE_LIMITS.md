# Firmware parser resource limits

Firmware inputs are untrusted. The desktop application uses the conservative
`ParserLimits` defaults below. These are input-processing limits, separate from
the 256 MiB default image-export span. BIN hashing and binary viewing remain
chunked; a 1 GiB BIN does not become an in-memory firmware byte array.

## Intel HEX

The parser reads at most 1,025 bytes while checking each record line. It validates
the marker, byte count, checksum, record type, address rules and end-of-file before
returning an image. It recognizes data (00), EOF (01), extended segment addresses
(02), start CS/IP (03), extended linear addresses (04), and start EIP (05).

Data is stored in contiguous chunks of at most 1 MiB, rather than a Python
dictionary entry for every address. Chunks are sorted and checked for overlaps
before they become segments. Identical duplicate bytes are also rejected: a
file never silently chooses which record wins. Multiple or mixed start-address
records are rejected. `metadata["start_address"]` retains the IntelHex-compatible
`None`, `{"CS": ..., "IP": ...}`, or `{"EIP": ...}` representation.

| Limit | Default | Checked before |
| --- | ---: | --- |
| `hex_source_bytes` | 32 MiB | Reading record data, and again during streaming |
| `hex_data_bytes` | 8 MiB | Appending each record's payload |
| `hex_records` | 1,000,000 | Decoding each nonempty record |
| `hex_chunks` | 65,536 | Creating a noncontiguous chunk |
| Record line | 1,024 bytes | Decoding the line |
| Absolute data address | 32 bits | Appending payload bytes |

EOF is required; nonempty records after EOF are rejected. Empty lines and
surrounding ASCII whitespace are accepted. Errors include the source line and
file offset. Limits concern populated bytes, so sparse address gaps do not cause
allocation of the full address span. Normal legal files are cross-checked against
the independent `intelhex` library in the tests, including types 02/04, types
03/05, sparse/out-of-order records, 64 KiB boundaries and empty EOF-only images.

## ELF32 / ELF64

Only fixed-size ELF headers are parsed initially. Header counts, entry sizes and
file ranges are checked before constructing section/symbol output. The parser
does not create pyelftools section or dynamic-segment objects that can resolve
strings before the budgets have been validated. pyelftools structures still
decode the ELF headers and symbol entries for both byte orders.

| Limit | Default | Scope |
| --- | ---: | --- |
| `elf_sections` | 4,096 | Section header count, including extended ELF counts |
| `elf_segments` | 4,096 | Program header count |
| `elf_table_bytes` | 16 MiB | Sum of string/symbol table sizes; each table counts the larger of stored and decompressed size |
| `elf_decompressed_section_bytes` | 16 MiB | Declared decompressed size of each `SHF_COMPRESSED` section |
| `elf_total_decompressed_bytes` | 32 MiB | Sum of all declared compressed-section output sizes |
| `elf_symbols` | 100,000 | Sum of symbol entries, checked before parsing names |
| `elf_name_bytes` | 4,096 | Each section/symbol name before its terminator |
| `elf_total_name_bytes` | 8 MiB | Sum of names emitted into metadata, including repeated names |

Compressed headers are inspected before decompression. Zlib is the supported
ELF compression type. Required string/symbol tables are decompressed with an
explicit output bound; incorrect declared sizes, truncated streams and trailing
compressed data are rejected. Other section contents are not expanded merely
to display metadata. Unsupported compression types fail with a specific error.

Symbol entry sizes and linked string-table indexes are validated; name lookup
cannot read beyond the linked string table. ELF class address overflows and
out-of-file ranges fail explicitly. Error messages include the section name when
available, its index, and file offset. A malformed section-name table can prevent
resolving a name; its index and file offset are still reported.

`.bss`/`SHT_NOBITS` has zero file bytes. Non-`SHF_ALLOC` tables/debug sections have
zero runtime memory bytes. PT_LOAD export uses file data, excluding memory-only
tails. Extended header counts and ARM/RISC-V metadata remain supported.

## Trusted overrides and cancellation

Limits cannot be supplied by a firmware/configuration file. A trusted Python API
caller may explicitly supply a different frozen `ParserLimits` instance:

```python
from embedded_toolkit.core.firmware import FirmwareImage, ParserLimits

image = FirmwareImage.open(
    "large.hex",
    limits=ParserLimits(hex_source_bytes=64 * 1024**2, hex_data_bytes=16 * 1024**2),
)
```

The legacy explicit `max_symbols=` argument remains supported. Increasing a
budget increases possible memory/CPU use; the GUI does not silently retry with a
higher budget. Limit errors identify the exceeded budget and suggest an explicit
trusted override or smaller input.

Cancellation is checked for every HEX record/chunk, ELF header, section and
symbol. An individual zlib table expansion is bounded by the checked section
limit. Source size/mtime changes during parsing are detected. Hashing reads only
the initial file size, so an indefinitely growing file cannot keep the operation
alive; a changed/truncated source returns an error.

`analyze_image(image)` hashes an already parsed `FirmwareImage` and reuses its
section/symbol metadata. The firmware GUI uses this path, so opening a file does
not parse it twice or retain two copies of the bounded tables. The existing
`analyze_firmware(path, ...)` API remains available. Reusing an image whose source
size/mtime changed since parsing fails explicitly.

## Measured Python-heap comparison

Run `uv run python benchmarks/firmware_resources.py` to reproduce this generated
input experiment. It compares the original IntelHex dictionary-loading approach
against the streaming implementation. No proprietary firmware is used.

Measured on Windows 11 build 26200, CPython 3.12.13, 2026-11-29. A generated
1,048,576-byte payload produces a 2,883,852-byte HEX using 16-byte data records.

| Parser | Traced peak Python heap | Retained Python heap | Time with tracing |
| --- | ---: | ---: | ---: |
| IntelHex dictionary loading | 85,295,475 bytes | 75,491,434 bytes | 1.484 s |
| Bounded streaming parser | 2,211,885 bytes | 1,051,615 bytes | 2.154 s |

This is `tracemalloc` Python-heap evidence, not process RSS or a throughput claim.
Imports and fixture generation occur before tracing. Both runs use a freshly
generated file already in the filesystem cache. These observations cover this
fixture and environment, not a universal peak-memory guarantee. Resource budgets
bound parser allocations; Python object overhead and GUI metadata rendering add
memory beyond the numeric byte budgets.
