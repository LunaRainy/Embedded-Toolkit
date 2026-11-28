"""Versioned, atomic JSON settings independent from Qt."""

import copy
import json
import time
from pathlib import Path
from typing import Any

from embedded_toolkit.core.files import atomic_output

DEFAULTS: dict[str, Any] = {
    "version": 1,
    "theme": "system",
    "language": "zh_CN",
    "geometry": "",
    "recent_files": [],
    "serial": {"port": "", "baudrate": 115200, "max_lines": 100000},
    "commands": [],
    "register_templates": [],
    "crc": {},
    "flash": {},
    "protocol": {},
}


class SettingsError(ValueError):
    """Invalid settings retained for user-directed recovery."""


class SettingsStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        self.error: str | None = None
        self.backup: Path | None = None

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self.data
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise SettingsError("Configuration root must be an object")
            version = value.get("version", 0)
            if type(version) is not int or version not in (0, 1):
                raise SettingsError(f"Unsupported settings version: {version}")
            if version == 0:
                value["version"] = 1
            if value.get("theme", "system") not in ("light", "dark", "system"):
                raise SettingsError("Invalid theme")
            if value.get("language", "zh_CN") not in ("zh_CN", "en"):
                raise SettingsError("Invalid language")
            for name in ("serial", "crc", "flash", "protocol"):
                if name in value and not isinstance(value[name], dict):
                    raise SettingsError(f"{name} must be an object")
            for name in ("commands", "register_templates", "recent_files"):
                if name in value and not isinstance(value[name], list):
                    raise SettingsError(f"{name} must be an array")
            if not isinstance(value.get("geometry", ""), str):
                raise SettingsError("geometry must be text")
            self.data.update(value)
            self.error = None
        except (OSError, ValueError) as exc:
            self.error = f"{self.path}: {exc}"
            raise SettingsError(self.error) from exc
        return self.data

    def recover(self) -> Path | None:
        """Keep the corrupt original before explicitly restoring defaults."""
        if self.path.exists():
            backup = self.path.with_name(f"{self.path.name}.corrupt-{time.time_ns()}")
            self.path.rename(backup)
            self.backup = backup
        self.data = copy.deepcopy(DEFAULTS)
        self.error = None
        self.save()
        return self.backup

    def save(self) -> None:
        if self.error:
            raise SettingsError("Recover the damaged configuration before saving")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.data, ensure_ascii=False, indent=2).encode("utf-8")
        with atomic_output(self.path, overwrite=True) as stream:
            stream.write(raw)

    def add_recent(self, path: str | Path) -> None:
        normalized = str(Path(path).resolve())
        self.data["recent_files"] = [normalized] + [
            p for p in self.data["recent_files"] if p != normalized
        ][:19]
