import time
from types import SimpleNamespace

import pytest

from embedded_toolkit.services.serial_service import (
    SerialConfig,
    SerialService,
    encode_send,
    scan_ports,
)


def wait_for(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Serial condition did not become true")


def test_loopback_raw_recording_and_shutdown(tmp_path):
    received = []
    service = SerialService(SerialConfig("loop://", display_limit=1), received.append)
    raw = tmp_path / "raw.bin"
    service.start_recording(raw)
    service.start()
    try:
        wait_for(lambda: service.connected)
        with pytest.raises(RuntimeError, match="already"):
            service.start()
        service.send(b"abc")
        wait_for(lambda: service.rx_bytes == 3)
        service.set_lines(False, False)
        payload = tmp_path / "send.bin"
        payload.write_bytes(bytes(range(256)) * 8)
        service.send_file(payload)
        wait_for(lambda: sum(map(len, received)) == 2051)
        assert b"".join(received) == b"abc" + payload.read_bytes()
        assert service.tx_bytes == 2051
        assert service.stats["rx_rate"] > 0
        assert service.stats["evicted_records"] > 0
        records = service.drain()
        assert len(records) == 1
        assert records[0].direction in ("TX", "RX")
        assert service.drain() == []
        with pytest.raises(RuntimeError, match="active"):
            service.start_recording(tmp_path / "unwanted")
        assert not (tmp_path / "unwanted").exists()
        with pytest.raises(ValueError):
            service.send(b"x" * (1024 * 1024 + 1))
    finally:
        service.stop()
    assert not service.connected
    assert not service.running
    assert raw.read_bytes() == b"abc" + payload.read_bytes()
    with pytest.raises(RuntimeError):
        service.send(b"x")
    with pytest.raises(RuntimeError):
        service.send_file(payload)
    with pytest.raises(RuntimeError):
        service.set_lines(True, True)
    with pytest.raises(ValueError):
        service.drain(-1)
    with pytest.raises(FileExistsError):
        service.start_recording(raw)
    service.stop()


@pytest.mark.parametrize(
    "config",
    [
        SerialConfig(""),
        SerialConfig("socket://host:1234"),
        SerialConfig("loop://", baudrate=0),
        SerialConfig("loop://", bytesize=9),
        SerialConfig("loop://", stopbits=3),
        SerialConfig("loop://", parity="NO"),
        SerialConfig("loop://", parity=""),
        SerialConfig("loop://", display_limit=0),
    ],
)
def test_invalid_config(config):
    with pytest.raises(ValueError):
        SerialService(config)


def test_encoding_and_port_metadata(monkeypatch):
    assert encode_send("41 42", "HEX", ending="CRLF") == b"AB\r\n"
    assert encode_send("a", "ASCII", ending="LF") == b"a\n"
    assert encode_send("字", "UTF-8") == "字".encode()
    for text, mode in [("GG", "HEX"), ("字", "ASCII")]:
        with pytest.raises(ValueError):
            encode_send(text, mode)
    with pytest.raises(ValueError):
        encode_send("a", "UTF-8", ending="bad")
    with pytest.raises(LookupError):
        encode_send("a", "UTF-8", encoding="not-an-encoding")
    monkeypatch.setattr(
        "embedded_toolkit.services.serial_service.list_ports.comports",
        lambda: [SimpleNamespace(device="COM7", description="test", vid=0x1234, pid=None)],
    )
    assert scan_ports() == [{"port": "COM7", "description": "test", "vid": "1234", "pid": ""}]


def test_open_failure():
    def fail(*args, **kwargs):
        raise OSError("device missing")

    service = SerialService(SerialConfig("COM999"), factory=fail)
    service.start()
    wait_for(lambda: not service.running)
    assert "device missing" in service.last_error
    service.stop()


class BrokenPort:
    dtr = True
    rts = True
    in_waiting = 1

    def read(self, size):
        raise OSError("device unplugged")

    def close(self):
        pass


def test_disconnect_and_auto_reconnect():
    opens = []

    def factory(*args, **kwargs):
        opens.append(True)
        return BrokenPort()

    service = SerialService(SerialConfig("COM7", auto_reconnect=True), factory=factory)
    service.start()
    try:
        wait_for(lambda: len(opens) >= 2)
        assert "unplugged" in service.last_error
    finally:
        service.stop()


def test_partial_write_and_close_failure():
    class Port(BrokenPort):
        in_waiting = 0

        def read(self, size):
            time.sleep(0.005)
            return b""

        def write(self, data):
            return len(data) - 1

        def close(self):
            raise OSError("close failed")

    service = SerialService(SerialConfig("COM7"), factory=lambda *a, **k: Port())
    service.start()
    wait_for(lambda: service.connected)
    service.send(b"abc")
    wait_for(lambda: not service.running)
    assert "close failed" in service.last_error
    service.stop()


def test_stop_timeout_and_rates_decay():
    class Stuck:
        def is_alive(self):
            return True

        def join(self, timeout):
            pass

    service = SerialService(SerialConfig("loop://"))
    service._thread = Stuck()
    with pytest.raises(RuntimeError, match="timeout"):
        service.stop(timeout=0)
    service._thread = None
    service._record("RX", b"a")
    service._rates[0] = (time.monotonic() - 2, "RX", 1)
    assert service.stats["rx_rate"] == 0


def test_ten_millisecond_send_on_silent_backend():
    writes = []

    class Silent(BrokenPort):
        in_waiting = 0

        def __init__(self, timeout):
            self.timeout = timeout

        def read(self, size):
            if size:
                time.sleep(self.timeout)
            return b""

        def write(self, data):
            writes.append((time.monotonic(), data))
            return len(data)

    def factory(*args, **kwargs):
        assert kwargs["timeout"] <= 0.005
        return Silent(kwargs["timeout"])

    service = SerialService(SerialConfig("COM7"), factory=factory)
    service.start()
    try:
        wait_for(lambda: service.connected)
        start = time.monotonic()
        for index in range(10):
            service.send(bytes([index]))
            time.sleep(0.01)
        wait_for(lambda: len(writes) == 10)
        assert writes[-1][0] - start < 0.2
        assert b"".join(data for _, data in writes) == bytes(range(10))
        service.cancel_file()
        assert service._file_cancel.is_set()
    finally:
        service.stop()
