import json
import sys
from unittest.mock import Mock

import pytest

from esp_batch_flash import cli


@pytest.fixture
def command(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.bin").write_bytes(b"synthetic")
    (tmp_path / "flash_args").write_text("--flash_mode dio\n0x10000 app.bin\n")
    worker = Mock(return_value=(True, "ok"))
    monkeypatch.setattr(cli, "mock_flash_device", worker)
    monkeypatch.setattr(
        cli, "find_serial_ports", lambda: pytest.fail("unexpected discovery")
    )
    monkeypatch.setattr(cli, "get_mock_serial_ports", lambda n: ["COM1", "COM11"])

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["test", "--mock", *args])
        with pytest.raises(SystemExit) as exit:
            cli.main()
        return exit.value.code

    return worker, run


@pytest.mark.parametrize(
    "args",
    [
        ["--bin", "0x0:missing.bin"],
        ["--bin", "bad"],
        ["--bin", "0x10001:app.bin"],
        ["--ports", "COM1,COM2"],
        ["--ports", "COM1,COM1"],
        ["--flash-args", "missing"],
        ["--log-dir", "app.bin"],
        ["--timeout", "0"],
    ],
)
def test_no_start(command, args):
    worker, run = command
    assert run(*args) != 0
    worker.assert_not_called()


def test_missing_partition_and_ambiguous_basename(command, tmp_path):
    worker, run = command
    for folder in ["a", "b"]:
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "app.bin").write_bytes(b"other")
    for name in ["partition-table.bin", "absent/app.bin"]:
        (tmp_path / "flash_args").write_text(f"0x1000 {name}\n0x10000 app.bin\n")
        assert run() != 0
    worker.assert_not_called()


def test_port_identity():
    assert cli.select_ports(["COM1", "COM11"], "com1", True) == ["COM1"]
    with pytest.raises(ValueError):
        cli.select_ports(["/dev/ttyUSB11"], "1", False)


@pytest.mark.parametrize(
    "value", [(False, "Resetting"), None, TimeoutError(), (1, "success")]
)
def test_terminal_state(command, tmp_path, value):
    worker, run = command

    def finish(port, *args):
        cli.device_progress[port] = {"status": "✅ Resetting", "progress": 1.0}
        if isinstance(value, Exception):
            raise value
        return value

    worker.side_effect = finish
    assert run("--ports", "COM1") == 1
    assert run("--no-progress", "--ports", "COM1") == 1
    logs = list(tmp_path.rglob("events.jsonl"))
    assert len(logs) == 2
    for log in logs:
        first, last = map(json.loads, log.read_text().splitlines())
        assert first["code"] == "FAILED" and last["failed"] == 1
