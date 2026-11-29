"""Versioned, atomic JSON settings independent from Qt."""

import base64
import binascii
import copy
import time
from pathlib import Path
from typing import Any

from embedded_toolkit.core.configuration import dump_config_json, load_config_json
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
            if self.path.stat().st_size > 4 * 1024 * 1024:
                raise SettingsError("Configuration exceeds 4 MiB safety limit")
            value = load_config_json(self.path.read_text(encoding="utf-8"))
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
            for name in ("serial", "crc", "flash", "protocol", "modules"):
                if name in value and not isinstance(value[name], dict):
                    raise SettingsError(f"{name} must be an object")
            for name in ("commands", "register_templates", "recent_files"):
                if name in value and not isinstance(value[name], list):
                    raise SettingsError(f"{name} must be an array")
            if not isinstance(value.get("geometry", ""), str):
                raise SettingsError("geometry must be text")
            geometry = value.get("geometry", "")
            try:
                base64.b64decode(geometry, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise SettingsError("geometry must contain valid base64") from exc
            serial = value.get("serial", {})
            limit = serial.get("max_lines", 100000)
            if type(limit) is not int or not 100 <= limit <= 1000000:
                raise SettingsError("serial.max_lines must be an integer from 100 to 1000000")
            baudrate = serial.get("baudrate", 115200)
            if type(baudrate) is not int or baudrate <= 0:
                raise SettingsError("serial.baudrate must be a positive integer")
            modules = value.get("modules", {})
            if any(not isinstance(state, dict) for state in modules.values()):
                raise SettingsError("Each saved workspace state must be an object")
            crc = modules.get("ChecksumPage", {})
            if crc.get("algorithm") == "Custom CRC":
                width = crc.get("width", 32)
                if type(width) is not int or not 1 <= width <= 64:
                    raise SettingsError("Custom CRC width must be an integer from 1 to 64")
            commands = modules.get("SerialPage", {}).get("commands", [])
            if not isinstance(commands, list) or any(
                not isinstance(command, dict)
                or any(
                    not isinstance(command.get(key), str)
                    for key in ("name", "text", "mode", "ending")
                )
                for command in commands
            ):
                raise SettingsError("Saved serial commands require name/text/mode/ending strings")
            candidate = copy.deepcopy(DEFAULTS)
            candidate.update(value)
            # A compact file can expand beyond the persisted format's budget.
            # Detect it before accepting settings that could never be saved.
            dump_config_json(candidate)
            self.data = candidate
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
        raw = dump_config_json(self.data).encode("utf-8")
        with atomic_output(self.path, overwrite=True) as stream:
            stream.write(raw)

    def add_recent(self, path: str | Path) -> None:
        normalized = str(Path(path).resolve())
        self.data["recent_files"] = [normalized] + [
            p for p in self.data["recent_files"] if p != normalized
        ][:19]
