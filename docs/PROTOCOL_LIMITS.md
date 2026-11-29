# Protocol input and result budgets

Protocol JSON is decoded with the shared strict configuration reader: at most
1 MiB UTF-8 text and 16 nesting levels. Duplicate keys, nonfinite numbers,
unpaired Unicode surrogates and unknown schema keys are rejected. Version must
be integer `1`; JSON `true` and `1.0` are not versions. All integer fields reject
booleans, floating point and strings. `FrameField.signed` must be a JSON boolean.

The configuration name is limited to 256 UTF-8 bytes. Each header/trailer marker
is at most 4,096 decoded bytes, and its source HEX string is limited before
decoding. Frame length remains at most 16 MiB; internal buffer at most 32 MiB.
There are at most 128 fields, each name at most 128 UTF-8 bytes with no control
characters. Each field is at most 1,024 bytes; their lengths total at most 16 KiB
per frame. These limits prevent tiny frames from expanding into unbounded lists
of parsed fields or arbitrarily large decimal/display strings.

Delimited parsing uses incremental KMP scanning, so incomplete frames do not
rescan the full retained buffer on every feed. Noise is skipped to the next
candidate header. Oversize frames without a header are discarded through their
next complete delimiter, retaining partial delimiters across feeds. A complete
valid frame later in the same input block remains available. Equal header and
trailer markers use separate framing bytes; the header is not its own trailer.

`feed(data)` retains its list-returning API, with these batch limits:

- Input: 1 MiB.
- Results: 65,536 frames and 16,384 parsed fields.
- Estimated text representation: 8 MiB (a conservative accounting budget).

A list-result budget error raises `ProtocolResourceError`, restores the stream
buffer/offset/counters/search state from before the call, and tells the caller to
use smaller chunks or `iter_feed`. It never silently returns a truncated list.

`iter_feed(data, *, cancel=None, max_work_bytes=32*1024**2)` yields frames without
accumulating the whole result list. It accepts a `threading.Event` for
cancellation. Consume the iterator fully before feeding again. Closing or
cancelling early preserves already-fed buffer data but does not retain later
input chunks that the iterator has not yet fed; the caller owns that input.

A work budget accounts for candidate/header scans, frame copies, configured
fields and checksum work (Modbus CRC costs eight units per input byte). This
prevents an input full of plausible invalid frames from causing unbounded
rechecks. `iter_feed` callers may explicitly choose a trusted work budget up to
1 GiB; otherwise use bounded input chunks. Cancellation is checked between
candidates/input chunks and every 4,096 bytes during Modbus CRC. Normal 64 KiB
batches of the default or Modbus example protocol stay within the defaults.

The parser copies its validated configuration at construction, so later edits to
the caller's configuration do not change an active parser's framing rules.
Regression tests cover strict schema rejection, every split of equal framing
markers, oversize-noise recovery, linear scan counts, rollback and iterator
cancellation. These are software validation results, not real hardware testing.
