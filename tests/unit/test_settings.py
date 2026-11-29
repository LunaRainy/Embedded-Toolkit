import json

import pytest

from embedded_toolkit.services.settings import SettingsError, SettingsStore


def test_defaults_save_reload_recent(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    store = SettingsStore(path)
    assert store.load()["language"] == "zh_CN"
    store.data["theme"] = "dark"
    for i in range(30):
        store.add_recent(tmp_path / str(i))
    store.add_recent(tmp_path / "29")
    assert len(store.data["recent_files"]) == 20
    store.save()
    assert SettingsStore(path).load()["theme"] == "dark"
    other = SettingsStore(tmp_path / "other.json")
    assert other.data["serial"]["baudrate"] == 115200


@pytest.mark.parametrize(
    "value",
    [
        "{broken",
        "[]",
        '{"version": 999}',
        '{"version": true}',
        '{"theme": "invalid"}',
        '{"language": "xx"}',
        '{"serial": []}',
        '{"commands": {}}',
        '{"geometry": 3}',
        '{"geometry": "invalid!"}',
        '{"serial": {"max_lines": "many"}}',
        '{"serial": {"baudrate": -1}}',
        '{"modules": []}',
        '{"modules": {"ChecksumPage": []}}',
        '{"modules": {"ChecksumPage": {"algorithm": "Custom CRC", "width": "bad"}}}',
        '{"modules": {"SerialPage": {"commands": {}}}}',
        '{"modules": {"SerialPage": {"commands": [null]}}}',
        '{"modules": {"SerialPage": {"commands": [{"name": 42}]}}}',
    ],
)
def test_corruption_and_recovery(tmp_path, value):
    path = tmp_path / "settings.json"
    path.write_text(value)
    store = SettingsStore(path)
    with pytest.raises(SettingsError):
        store.load()
    with pytest.raises(SettingsError, match="Recover"):
        store.save()
    backup = store.recover()
    assert backup.read_text() == value
    assert json.loads(path.read_text())["version"] == 1
    assert store.error is None


def test_migration_and_empty_recovery(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"theme": "light"}')
    store = SettingsStore(path)
    assert store.load()["version"] == 1
    assert store.data["theme"] == "light"
    assert SettingsStore(tmp_path / "absent").recover() is None


def test_load_permission_failure(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text("{}")
    monkeypatch.setattr(
        type(path), "read_text", lambda *a, **kw: (_ for _ in ()).throw(OSError("denied"))
    )
    with pytest.raises(SettingsError, match="denied"):
        SettingsStore(path).load()


def test_oversized_settings(tmp_path):
    path = tmp_path / "large.json"
    with path.open("wb") as stream:
        stream.truncate(4 * 1024 * 1024 + 1)
    with pytest.raises(SettingsError, match="safety limit"):
        SettingsStore(path).load()
