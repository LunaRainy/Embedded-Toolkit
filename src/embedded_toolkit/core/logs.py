"""Streaming text logs with bounded lines, preview limits and regex deadlines."""

import codecs
import datetime as dt
import hashlib
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import regex
from charset_normalizer import from_bytes

from embedded_toolkit.core.files import CancelledError, atomic_output

LEVEL_PATTERN = re.compile(r"\b(DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|TRACE)\b", re.IGNORECASE)
TIMESTAMP_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?")
LOG_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL", "TRACE", "UNKNOWN")
MAX_REGEX_CHARS = 8192


@dataclass(frozen=True)
class LogRecord:
    offset: int
    end: int
    text: str
    level: str
    timestamp: dt.datetime | None
    truncated: bool = False
    complete: bool = True


@dataclass
class LogQuery:
    keywords: tuple[str, ...] = ()
    operator: str = "AND"
    pattern: str = ""
    levels: tuple[str, ...] = ()
    start: dt.datetime | None = None
    end: dt.datetime | None = None
    timestamp_pattern: str = ""
    timestamp_format: str = "%Y-%m-%d %H:%M:%S"
    level_pattern: str = ""
    level_aliases: dict[str, str] = field(default_factory=dict)
    regex_timeout: float = 0.02

    def validate(self) -> None:
        if self.operator not in ("AND", "OR"):
            raise ValueError("Keyword operator must be AND or OR")
        if (
            len(self.keywords) > 128
            or any(not isinstance(word, str) or len(word) > 4096 for word in self.keywords)
            or sum(map(len, self.keywords)) > 65536
        ):
            raise ValueError(
                "Keywords are limited to 128 entries, 4096 characters each, 65536 total"
            )
        if not 0 < self.regex_timeout <= 1:
            raise ValueError("Regex timeout must be greater than 0 and at most 1 second")
        if any(
            value is not None and value.utcoffset() is not None for value in (self.start, self.end)
        ):
            raise ValueError(
                "Time filters use local wall-clock timestamps without timezone offsets"
            )
        if "%z" in self.timestamp_format or "%Z" in self.timestamp_format:
            raise ValueError(
                "Custom timestamp format must use local wall-clock time without timezone"
            )
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start timestamp exceeds end timestamp")
        for name in ("pattern", "timestamp_pattern", "level_pattern"):
            expression = getattr(self, name)
            if not isinstance(expression, str) or len(expression) > MAX_REGEX_CHARS:
                raise ValueError(f"{name} must be text of at most {MAX_REGEX_CHARS} characters")
            if expression:
                try:
                    regex.compile(expression)
                except RecursionError as exc:
                    raise ValueError(
                        f"{name}: regex nesting exceeds the parser resource limit"
                    ) from exc
        if not isinstance(self.level_aliases, dict) or len(self.level_aliases) > 128:
            raise ValueError("Level aliases must be a JSON object with at most 128 entries")
        if any(
            not isinstance(key, str)
            or not isinstance(value, str)
            or len(key) > 128
            or value not in LOG_LEVELS
            for key, value in self.level_aliases.items()
        ):
            raise ValueError(
                "Level aliases must map short string codes to standard uppercase levels"
            )


@dataclass
class LogSummary:
    total: int = 0
    matched: int = 0
    unparsed_timestamps: int = 0
    truncated_lines: int = 0
    levels: dict[str, int] = field(default_factory=dict)
    repeats: list[tuple[str, int]] = field(default_factory=list)
    errors: list[tuple[str, int]] = field(default_factory=list)
    preview: list[LogRecord] = field(default_factory=list)
    distinct_limit_reached: bool = False


def detect_encoding(path: str | Path) -> str:
    with Path(path).open("rb") as stream:
        return detect_encoding_sample(stream.read(65536))


def detect_encoding_sample(sample: bytes) -> str:
    """Identify a bounded sample, also usable with an already-retained file handle."""
    sample = sample[:65536]
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if sample.startswith(b"\xff\xfe\x00\x00"):
        return "utf-32-le"
    if sample.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32-be"
    if sample.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if sample.startswith(b"\xfe\xff"):
        return "utf-16-be"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        match = from_bytes(sample).best()
        if match is None:
            raise ValueError(
                "Unable to identify log encoding; select an encoding manually"
            ) from None
        return match.encoding


def parse_timestamp(text: str, query: LogQuery | None = None) -> dt.datetime | None:
    if query and query.timestamp_pattern:
        match = regex.search(query.timestamp_pattern, text, timeout=query.regex_timeout)
        if match is None:
            return None
        value = match.group(1) if match.lastindex else match.group()
        try:
            return dt.datetime.strptime(value, query.timestamp_format)
        except ValueError:
            return None
    match = TIMESTAMP_PATTERN.search(text)
    if match:
        try:
            return dt.datetime.fromisoformat(match.group().replace(",", "."))
        except ValueError:
            return None
    return None


def parse_level(text: str, query: LogQuery | None = None) -> str:
    if query and query.level_pattern:
        match = regex.search(query.level_pattern, text, timeout=query.regex_timeout)
        if match is None:
            return "UNKNOWN"
        value = match.group(1) if match.lastindex else match.group()
        level = query.level_aliases.get(value, value.upper().replace("WARNING", "WARN"))
        # Never turn arbitrary captured log text into unbounded counter keys.
        return level if level in LOG_LEVELS else "UNKNOWN"
    match = LEVEL_PATTERN.search(text)
    return match.group().upper().replace("WARNING", "WARN") if match else "UNKNOWN"


def _stream_encoding(path: str | Path, encoding: str) -> str:
    encoding = codecs.lookup(encoding).name
    if encoding in ("utf-16", "utf-32"):
        encoding = detect_encoding(path)
        if not encoding.startswith(("utf-16-", "utf-32-")):
            raise ValueError("UTF-16/32 without an explicit endianness requires a BOM")
    return encoding


def iter_records(
    path: str | Path,
    encoding: str = "utf-8",
    offset: int = 0,
    max_line_bytes: int = 256 * 1024,
    cancel: threading.Event | None = None,
    query: LogQuery | None = None,
) -> Iterator[LogRecord]:
    if offset < 0 or offset > Path(path).stat().st_size:
        raise ValueError("Log offset is outside the file")
    if max_line_bytes <= 0:
        raise ValueError("Maximum preview line length must be positive")
    encoding = _stream_encoding(path, encoding)
    unit = 4 if encoding.startswith("utf-32-") else 2 if encoding.startswith("utf-16-") else 1
    delimiter = "\n".encode("utf-8" if encoding == "utf-8-sig" else encoding)
    if unit == 1 and delimiter != b"\n":
        raise ValueError("Encoding does not use a supported newline representation")
    if offset % unit:
        raise ValueError("Log offset is not aligned to the encoding's code-unit size")
    with Path(path).open("rb") as stream:
        stream.seek(offset)
        while True:
            if cancel and cancel.is_set():
                raise CancelledError("Log operation cancelled")
            start = stream.tell()
            preview = bytearray()
            total = 0
            complete = False
            while True:
                if cancel and cancel.is_set():
                    raise CancelledError("Log operation cancelled")
                raw = stream.readline(max_line_bytes + unit)
                # Byte LF may occur inside a multibyte codepoint. Complete its code
                # unit and accept only the encoding's exact LF delimiter.
                remainder = stream.tell() % unit
                if remainder:
                    raw += stream.read(unit - remainder)
                if not raw:
                    break
                total += len(raw)
                preview.extend(raw[: max(0, max_line_bytes - len(preview))])
                if raw.endswith(delimiter):
                    complete = True
                    break
            if total == 0:
                break
            truncated = total > max_line_bytes
            text = preview.decode(encoding, errors="replace").rstrip("\r\n")
            if start == 0:
                text = text.removeprefix("\ufeff")
            try:
                level = parse_level(text, query)
                timestamp = parse_timestamp(text, query)
            except TimeoutError as exc:
                raise TimeoutError(
                    f"Log format regex timed out at record byte offset 0x{start:X}"
                ) from exc
            yield LogRecord(
                start,
                stream.tell(),
                text,
                level,
                timestamp,
                truncated,
                complete,
            )


def read_page(
    path: str | Path,
    offset: int = 0,
    limit: int = 500,
    encoding: str = "utf-8",
    cancel: threading.Event | None = None,
    complete_only: bool = False,
) -> tuple[list[LogRecord], int]:
    if not 1 <= limit <= 10000:
        raise ValueError("Page size must be 1–10000 records")
    output: list[LogRecord] = []
    for record in iter_records(path, encoding, offset, cancel=cancel):
        if complete_only and not record.complete:
            break
        output.append(record)
        if len(output) == limit:
            break
    return output, output[-1].end if output else offset


def timestamp_delta(first: LogRecord, second: LogRecord) -> float:
    if first.timestamp is None or second.timestamp is None:
        raise ValueError("Both selected records need a recognized timestamp")
    return (second.timestamp - first.timestamp).total_seconds()


def _inspect_full_record(
    source,
    record: LogRecord,
    encoding: str,
    keywords: tuple[str, ...],
    cancel: threading.Event | None,
) -> tuple[str, list[bool]]:
    """Scan a long record without materializing it, including cross-chunk matches."""
    source.seek(record.offset)
    remaining = record.end - record.offset
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    folded_words = [word.casefold() for word in keywords]
    found = [not word for word in folded_words]
    overlap = max((len(word) - 1 for word in folded_words), default=0)
    tail = ""
    while remaining:
        if cancel and cancel.is_set():
            raise CancelledError("Long log record scan cancelled")
        block = source.read(min(remaining, 65536))
        if not block:
            raise OSError(f"Source log changed while scanning record at offset 0x{record.offset:X}")
        remaining -= len(block)
        digest.update(block)
        text = tail + decoder.decode(block, final=remaining == 0).casefold()
        for index, word in enumerate(folded_words):
            if not found[index] and word in text:
                found[index] = True
        tail = text[-overlap:] if overlap else ""
    return digest.hexdigest(), found


def scan_logs(
    path: str | Path,
    query: LogQuery,
    *,
    encoding: str = "utf-8",
    preview_limit: int = 1000,
    output: str | Path | None = None,
    overwrite: bool = False,
    progress: Callable[[int], None] | None = None,
    cancel: threading.Event | None = None,
) -> LogSummary:
    """Filter entire file; export all matches while retaining only a bounded preview.

    Lines without recognized timestamps remain eligible under a time filter; the
    summary reports their count. Long lines are previewed with truncation but an
    exported matching record retains its complete original bytes. Keyword filters
    and duplicate hashes inspect complete records. Arbitrary regex filtering of
    a record exceeding 256 KiB fails explicitly. Timestamp/level recognition and
    error grouping inspect its bounded prefix, reported by truncated_lines.
    """
    query.validate()
    if not 0 <= preview_limit <= 10000:
        raise ValueError("Preview limit must be 0–10000")
    source = Path(path)
    if output and source.resolve() == Path(output).resolve():
        raise ValueError("Filtered export cannot overwrite the source log")
    compiled = regex.compile(query.pattern) if query.pattern else None
    summary = LogSummary()
    levels: Counter[str] = Counter()
    repeats: Counter[str] = Counter()
    repeat_examples: dict[str, str] = {}
    errors: Counter[str] = Counter()
    size = source.stat().st_size

    def run(destination=None) -> None:
        with source.open("rb") as original:
            for record in iter_records(source, encoding, cancel=cancel, query=query):
                summary.total += 1
                summary.unparsed_timestamps += int(record.timestamp is None)
                summary.truncated_lines += int(record.truncated)
                levels[record.level] += 1
                if record.truncated and compiled:
                    raise ValueError(
                        f"Regex resource limit: record at offset 0x{record.offset:X} "
                        "exceeds 262144 bytes. Use keyword filtering or split the record."
                    )
                if record.truncated:
                    digest, keyword_matches = _inspect_full_record(
                        original, record, _stream_encoding(source, encoding), query.keywords, cancel
                    )
                else:
                    digest = hashlib.sha256(record.text.encode("utf-8")).hexdigest()
                    keyword_matches = [
                        word.casefold() in record.text.casefold() for word in query.keywords
                    ]
                if digest in repeats or len(repeats) < 50000:
                    repeats[digest] += 1
                    repeat_examples.setdefault(digest, record.text[:512])
                else:
                    summary.distinct_limit_reached = True
                if record.level in ("ERROR", "FATAL"):
                    # Variable timestamps/numbers are removed for a useful error grouping.
                    key = re.sub(r"\d+", "#", record.text)[:512]
                    if key in errors or len(errors) < 50000:
                        errors[key] += 1
                matches = not keyword_matches or (
                    all(keyword_matches) if query.operator == "AND" else any(keyword_matches)
                )
                if query.levels and record.level not in query.levels:
                    matches = False
                if compiled:
                    try:
                        regex_match = compiled.search(record.text, timeout=query.regex_timeout)
                    except TimeoutError as exc:
                        raise TimeoutError(
                            f"Search regex timed out at record byte offset 0x{record.offset:X}"
                        ) from exc
                    if not regex_match:
                        matches = False
                if record.timestamp is not None:
                    if query.start and record.timestamp < query.start:
                        matches = False
                    if query.end and record.timestamp > query.end:
                        matches = False
                if matches:
                    summary.matched += 1
                    if len(summary.preview) < preview_limit:
                        summary.preview.append(record)
                    if destination:
                        original.seek(record.offset)
                        remaining = record.end - record.offset
                        while remaining:
                            if cancel and cancel.is_set():
                                raise CancelledError("Log export cancelled")
                            block = original.read(min(remaining, 65536))
                            if not block:
                                raise OSError("Source log changed during export")
                            destination.write(block)
                            remaining -= len(block)
                if progress and (summary.total % 256 == 0 or record.end == size):
                    progress(min(100, int(record.end * 100 / max(size, 1))))

    if output:
        with atomic_output(output, overwrite=overwrite) as destination:
            run(destination)
    else:
        run()
    summary.levels = dict(levels)
    summary.repeats = [
        (repeat_examples[digest], count) for digest, count in repeats.most_common(100) if count > 1
    ]
    summary.errors = errors.most_common(100)
    if progress:
        progress(100)
    return summary
