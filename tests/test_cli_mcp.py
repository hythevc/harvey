"""The CLI: `harvey mcp` starts the MCP server and keeps stdout for the
protocol, and `sourcecontacts` is another name for `harvey`."""

import json
import subprocess
import sys
import threading
import tomllib

import pytest
from mcp.types import LATEST_PROTOCOL_VERSION

import harvey.cli as cli
import harvey.mcp_server as srv
from harvey.paths import PROJECT_ROOT


def _run_cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["harvey", *argv])
    cli.main()


def test_sourcecontacts_is_an_alias_for_harvey():
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text())
    scripts = pyproject["project"]["scripts"]
    assert scripts["sourcecontacts"] == scripts["harvey"] == "harvey.cli:main"


def test_mcp_subcommand_runs_the_server(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(srv, "main", lambda: calls.append("run"))
    _run_cli(monkeypatch, "mcp")
    assert calls == ["run"]
    assert capsys.readouterr().out == ""


def test_mcp_failure_is_reported_on_stderr(monkeypatch, capsys):
    def fail():
        raise RuntimeError("server could not start")

    monkeypatch.setattr(srv, "main", fail)
    with pytest.raises(SystemExit) as exit_info:
        _run_cli(monkeypatch, "mcp")
    assert exit_info.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Error running 'harvey mcp': server could not start" in err


def test_harvey_mcp_writes_only_protocol_messages_to_stdout():
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "harvey.cli", "mcp"], cwd=PROJECT_ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    watchdog = threading.Timer(60, proc.kill)
    watchdog.start()
    try:
        replies = []
        for request in requests:
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            if "id" in request:
                # json.loads fails on any line that is not a protocol message.
                replies.append(json.loads(proc.stdout.readline()))
        proc.stdin.close()
        rest, err = proc.stdout.read(), proc.stderr.read()
        proc.wait()
    finally:
        watchdog.cancel()

    assert proc.returncode == 0, err
    assert rest == ""
    assert [r["id"] for r in replies] == [1, 2]
    assert replies[0]["result"]["serverInfo"]["name"] == "sourcecontacts"
    assert "pipeline_status" in {t["name"] for t in replies[1]["result"]["tools"]}
