"""Test-only power requests, scheduling evidence and atomic live progress.

Windows API references:
https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-setthreadexecutionstate
https://learn.microsoft.com/windows/win32/api/realtimeapiset/nf-realtimeapiset-queryunbiasedinterrupttime

The request prevents automatic system idle sleep only; it never requests the
display to stay on and cannot override explicit user sleep or a suspended host.
Every major observation gap invalidates a soak instead of being subtracted from
elapsed time or being followed by a catch-up transmit burst.
"""

import ctypes
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from embedded_toolkit.core.files import atomic_output

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class SchedulingGapError(RuntimeError):
    """The observed execution interval cannot count as an uninterrupted soak."""


class AwakeGuard:
    def __init__(self, setter=None, platform_name: str | None = None):
        self.setter = setter
        self.platform_name = platform_name or sys.platform
        self.status = {
            "api": "SetThreadExecutionState" if self.platform_name == "win32" else "unavailable",
            "requested_flags": ES_CONTINUOUS | ES_SYSTEM_REQUIRED,
            "display_required": False,
            "active": False,
            "released": False,
            "limitations": "Does not prevent explicit user sleep or host/process suspension",
        }

    def __enter__(self):
        if self.platform_name == "win32":
            if self.setter is None:
                library = ctypes.WinDLL("kernel32", use_last_error=True)
                self.setter = library.SetThreadExecutionState
                self.setter.argtypes = [ctypes.c_uint32]
                self.setter.restype = ctypes.c_uint32
            previous = self.setter(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            if not previous:
                raise OSError(
                    "SetThreadExecutionState failed; refusing an unprotected Windows soak"
                )
            self.status["active"] = True
            self.status["previous_execution_state"] = previous
        return self

    def __exit__(self, *args):
        if self.status["active"]:
            self.status["released"] = bool(self.setter(ES_CONTINUOUS))
            self.status["active"] = False
            if not self.status["released"] and not args[0]:
                raise OSError("Failed to release the Windows system-awake request")


def unbiased_clock():
    """Return a Windows working-time clock (seconds) or None when unavailable."""
    if sys.platform != "win32":
        return None
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    function = library.QueryUnbiasedInterruptTime
    function.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    function.restype = ctypes.c_int

    def read() -> float | None:
        value = ctypes.c_ulonglong()
        return value.value / 10000000 if function(ctypes.byref(value)) else None

    return read


class SchedulingMonitor:
    def __init__(self, max_gap: float = 2.0, clock=None, awake_clock=None):
        if not 0.1 <= max_gap <= 60:
            raise ValueError("Scheduling gap threshold must be 0.1–60 seconds")
        self.max_gap = max_gap
        self.clock = clock or time.perf_counter
        self.awake_clock = awake_clock if awake_clock is not None else unbiased_clock()
        self._lock = threading.Lock()
        self._marks: dict[str, tuple[float, float | None]] = {}
        self._max_intervals: dict[str, float] = {}
        self._events: list[dict] = []
        self._event_count = 0

    def tick(self, label: str, nominal_interval: float = 0.0) -> float:
        now = self.clock()
        awake = self.awake_clock() if self.awake_clock else None
        with self._lock:
            old = self._marks.get(label)
            self._marks[label] = (now, awake)
            if old is None:
                return 0.0
            interval = now - old[0]
            self._max_intervals[label] = max(self._max_intervals.get(label, 0), interval)
            if interval - nominal_interval > self.max_gap:
                awake_elapsed = awake - old[1] if awake is not None and old[1] is not None else None
                self._record(
                    {
                        "observer": label,
                        "observed_interval_seconds": interval,
                        "nominal_interval_seconds": nominal_interval,
                        "unbiased_working_elapsed_seconds": awake_elapsed,
                        "estimated_system_sleep_seconds": (
                            max(0, interval - awake_elapsed) if awake_elapsed is not None else None
                        ),
                        "detected_utc": datetime.now(UTC).isoformat(),
                    }
                )
            return interval

    def _record(self, event: dict) -> None:
        self._event_count += 1
        if len(self._events) < 100:
            self._events.append(event)

    def check_deadline(self, deadline: float) -> None:
        """Reject material pacing debt before it can create an artificial TX burst."""
        lateness = self.clock() - deadline
        if lateness > self.max_gap:
            with self._lock:
                self._record(
                    {
                        "observer": "writer_deadline",
                        "lateness_seconds": lateness,
                        "detected_utc": datetime.now(UTC).isoformat(),
                    }
                )
        self.ensure_healthy()

    def ensure_healthy(self) -> None:
        with self._lock:
            if self._event_count:
                raise SchedulingGapError(
                    f"Major scheduling gap invalidates this soak; "
                    f"no catch-up burst attempted: {json.dumps(self._events[0])}"
                )

    def report(self) -> dict:
        with self._lock:
            return {
                "maximum_allowed_gap_seconds": self.max_gap,
                "gap_count": self._event_count,
                "gaps": list(self._events),
                "maximum_observed_intervals_seconds": dict(self._max_intervals),
                "windows_unbiased_clock_available": self.awake_clock is not None,
                "policy": "Any major gap fails the run; elapsed time is never shortened or reset",
            }


class HeartbeatFile:
    def __init__(self, path: str | Path | None, kind: str, started_utc: str):
        self.path = Path(path) if path else None
        self.base = {"kind": kind, "pid": os.getpid(), "started_utc": started_utc}
        self._lock = threading.Lock()

    def write(self, data: dict) -> None:
        if self.path is None:
            return
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            value = {**self.base, "updated_utc": datetime.now(UTC).isoformat(), **data}
            with atomic_output(self.path, overwrite=True) as stream:
                stream.write(json.dumps(value, indent=2).encode("utf-8"))
