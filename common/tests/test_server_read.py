"""kd-server-read — the executor of servers.view (the servers of a call, the journal, the rate limit)."""

from __future__ import annotations

import importlib.util
import io
import json
from datetime import datetime, timedelta, timezone
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from kd import data_read, server_read

gate = data_read.gate  # the gate module as the executor imports it

INVENTORY = {
    "home": "example-stage",
    "prod": "example-prod",
    "servers": {
        "example-prod": {"host": "203.0.113.20", "exec_user": "root"},
        "example-stage": {"host": "203.0.113.10", "exec_user": "root"},
        "example-node": {"host": "203.0.113.30", "exec_user": "root"},
        "example-off": {"host": "203.0.113.40", "exec_user": "root"},
    },
}
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
COMMAND = "tail -n 50 /var/log/nginx/error.log"


@pytest.fixture
def env(tmp_path):
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(INVENTORY), encoding="utf-8")
    enabled = tmp_path / "servers.enabled"
    enabled.write_text("example-node\nexample-prod\nexample-stage\n", encoding="utf-8")
    return {
        "inventory": inventory,
        "enabled": enabled,
        "journal": tmp_path / "read.jsonl",
    }


def call(env, argv, agent="dev", results=None, now=NOW):
    out, err, calls = io.BytesIO(), io.StringIO(), []

    def runner(argv, timeout, limit):
        calls.append((argv, timeout, limit))
        host = argv[argv.index("--") - 1].split("@", 1)[1]
        return (results or {}).get(
            host, gate.Result(0, b"line of " + host.encode() + b"\n", False, False)
        )

    code = server_read.main(
        argv,
        agent=agent,
        home="/home/kd-data",
        inventory_path=str(env["inventory"]),
        enabled_path=str(env["enabled"]),
        journal_path=str(env["journal"]),
        runner=runner,
        out=out,
        err=err,
        now=lambda: now,
    )
    return code, out.getvalue(), err.getvalue(), calls


def records(env):
    if not env["journal"].exists():
        return []
    return [
        json.loads(line)
        for line in env["journal"].read_text(encoding="utf-8").splitlines()
    ]


@pytest.mark.parametrize("agent", ["dev", "analyst", "boss"])
def test_one_server_gets_the_command_as_written_with_the_read_key(env, agent):
    code, out, err, calls = call(env, ["example-prod", COMMAND], agent=agent)
    assert (code, out, err) == (0, b"line of 203.0.113.20\n", "")
    [(argv, timeout, limit)] = calls
    assert argv == data_read.ssh_argv(
        "/home/kd-data", "203.0.113.20", COMMAND, key=server_read.KEY_FILE
    )
    assert argv[argv.index("-i") + 1] == "/home/kd-data/.ssh/agent_read_ed25519"
    assert argv[-3:] == ["agent-ro@203.0.113.20", "--", COMMAND]
    assert timeout > gate.TIMEOUT and limit > gate.LIMIT
    start, result = records(env)
    assert start["event"] == "start" and start["agent"] == agent
    assert start["servers"] == ["example-prod"] and start["command"] == COMMAND
    assert (
        result["event"] == "result"
        and result["id"] == start["id"]
        and result["server"] == "example-prod"
    )
    assert (
        result["rc"],
        result["bytes"],
        result["truncated"],
        result["timed_out"],
    ) == (0, 21, False, False)


def test_the_data_key_stays_the_default_of_kd_data():
    argv = data_read.ssh_argv("/home/kd-data", "203.0.113.20", "x")
    assert argv[argv.index("-i") + 1] == "/home/kd-data/.ssh/agent_data_ed25519"


def test_a_refusal_of_the_gate_comes_back_with_its_code(env):
    refusal = gate.Result(
        126,
        "agent-ro-gate: отказ: это читает только сисадмин\n".encode("utf-8"),
        False,
        False,
    )
    code, out, err, calls = call(
        env, ["example-prod", "last"], results={"203.0.113.20": refusal}
    )
    assert code == 126 and "сисадмин" in out.decode("utf-8") and len(calls) == 1
    assert records(env)[-1]["rc"] == 126


def test_several_servers_come_in_the_order_asked_each_under_its_name(env):
    failed = gate.Result(2, b"no such file\n", False, False)
    code, out, err, calls = call(
        env, ["example-stage,example-prod", COMMAND], results={"203.0.113.20": failed}
    )
    assert code == 1 and err == ""
    assert (
        out
        == b"=== example-stage\nline of 203.0.113.10\n=== example-prod\nno such file\n(exit 2)\n"
    )
    assert len(calls) == 2
    start, *results = records(env)
    assert start["servers"] == ["example-stage", "example-prod"]
    assert sorted((r["server"], r["rc"]) for r in results) == [
        ("example-prod", 2),
        ("example-stage", 0),
    ]


def test_all_is_every_connected_server_in_the_inventorys_order(env):
    code, out, err, calls = call(env, ["all", "uptime"])
    assert code == 0
    assert [line for line in out.decode().splitlines() if line.startswith("===")] == [
        "=== example-prod",
        "=== example-stage",
        "=== example-node",
    ]
    assert records(env)[0]["servers"] == [
        "example-prod",
        "example-stage",
        "example-node",
    ]


def test_a_server_named_twice_is_read_once(env):
    code, out, err, calls = call(env, ["example-node,example-node", "uptime"])
    assert code == 0 and len(calls) == 1 and out == b"line of 203.0.113.30\n"


@pytest.mark.parametrize(
    "servers",
    ["example-off", "nowhere", "example-prod,example-off", "", ",", "Example-Prod"],
)
def test_an_unknown_or_unconnected_server_is_refused_before_any_connection(
    env, servers
):
    code, out, err, calls = call(env, [servers, "uptime"])
    assert code == server_read.EXIT_DENIED and calls == [] and out == b""
    assert "example-node, example-prod, example-stage" in err
    [record] = records(env)
    assert (
        record["event"] == "refused"
        and record["agent"] == "dev"
        and record["rc"] == server_read.EXIT_DENIED
    )


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["example-prod"],
        ["example-prod", "uptime", "extra"],
        ["example-prod", "  "],
        ["example-prod", "a\nb"],
    ],
)
def test_a_malformed_call_is_refused_with_the_usage(env, argv):
    code, out, err, calls = call(env, argv)
    assert (
        code == server_read.EXIT_USAGE
        and calls == []
        and "usage: kd-server-read" in err
    )


def test_a_command_longer_than_the_gate_takes_is_refused(env):
    code, out, err, calls = call(env, ["example-prod", "x" * 4097])
    assert code == server_read.EXIT_DENIED and calls == [] and "4096" in err


@pytest.mark.parametrize("agent", ["", "Dev", "a b", "../x"])
def test_no_agent_no_call(env, agent):
    code, out, err, calls = call(env, ["example-prod", "uptime"], agent=agent)
    assert code == server_read.EXIT_DENIED and calls == [] and records(env) == []


def test_no_journal_no_call(env, tmp_path):
    env["journal"] = tmp_path / "missing" / "read.jsonl"
    code, out, err, calls = call(env, ["example-prod", "uptime"])
    assert code == server_read.EXIT_ERROR and calls == [] and "journal" in err
    code, out, err, calls = call(env, ["nowhere", "uptime"])
    assert code == server_read.EXIT_ERROR and calls == []


def test_a_timeout_and_a_cut_are_marked(env):
    slow = gate.Result(-9, b"partial", True, True)
    code, out, err, calls = call(
        env, ["example-prod", "uptime"], results={"203.0.113.20": slow}
    )
    assert code == 124
    assert (
        out.startswith(b"partial") and b"output cut" in out and b"stopped after" in out
    )
    assert records(env)[-1]["rc"] == 124 and records(env)[-1]["timed_out"] is True


def test_the_sixty_first_call_of_a_minute_waits(env):
    for second in range(server_read.RATE):
        assert (
            call(
                env,
                ["example-node", "uptime"],
                now=NOW + timedelta(seconds=second % 50),
            )[0]
            == 0
        )
    code, out, err, calls = call(
        env, ["example-node", "uptime"], now=NOW + timedelta(seconds=55)
    )
    assert code == server_read.EXIT_BUSY and calls == [] and "60" in err
    assert (
        records(env)[-1]["event"] == "refused"
        and records(env)[-1]["rc"] == server_read.EXIT_BUSY
    )
    # another agent has its own count, and the minute passes
    assert (
        call(
            env,
            ["example-node", "uptime"],
            agent="analyst",
            now=NOW + timedelta(seconds=55),
        )[0]
        == 0
    )
    assert (
        call(env, ["example-node", "uptime"], now=NOW + timedelta(seconds=111))[0] == 0
    )


def test_refused_calls_spend_the_minute_and_cannot_push_it_out_of_sight(
    env, monkeypatch
):
    """A call refused before any server is a call of the minute too, and the count reads the journal back as far
    as the minute goes — long refused lines could push an agent's own calls out of a fixed tail (the review of
    KD-9509)."""
    monkeypatch.setattr(
        server_read, "JOURNAL_TAIL", 2048
    )  # the block the journal is read back by
    for second in range(40):
        assert (
            call(env, ["example-node", "uptime"], now=NOW + timedelta(seconds=second))[
                0
            ]
            == 0
        )
    long_name = "x" * 190
    for second in range(20):
        code = call(
            env, [long_name, "uptime"], now=NOW + timedelta(seconds=40 + second)
        )[0]
        assert code == server_read.EXIT_DENIED
    assert env["journal"].stat().st_size > 8 * 2048
    code, out, err, calls = call(
        env, ["example-node", "uptime"], now=NOW + timedelta(seconds=59)
    )
    assert code == server_read.EXIT_BUSY and calls == []
    # the refusals for the spent minute are not calls: the minute still passes
    for _ in range(5):
        assert (
            call(env, ["example-node", "uptime"], now=NOW + timedelta(seconds=59))[0]
            == server_read.EXIT_BUSY
        )
    assert (
        call(env, ["example-node", "uptime"], now=NOW + timedelta(seconds=125))[0] == 0
    )


def test_the_timeout_covers_the_gates_longest_command():
    """grep and tail outside /var/log first look through the file for a private key (up to the gate's timeout),
    then run (up to it again): the executor must not report that as a hung connection."""
    assert server_read.TIMEOUT >= 2 * gate.TIMEOUT + 20


def test_a_broken_journal_line_does_not_stop_the_count(env):
    env["journal"].write_text('not json\n{"event": "start"}\n[1]\n', encoding="utf-8")
    assert call(env, ["example-node", "uptime"])[0] == 0


def test_a_broken_inventory_is_an_error_not_a_guess(env):
    env["inventory"].write_text(
        '{"servers": {"example-prod": {"host": "not-an-address"}}}', encoding="utf-8"
    )
    code, out, err, calls = call(env, ["example-prod", "uptime"])
    assert code == server_read.EXIT_ERROR and calls == [] and "inventory" in err


def test_the_command_reaches_its_executor_through_the_data_channel_only():
    path = Path(__file__).resolve().parents[1] / "bin" / "kd-server-read"
    loader = SourceFileLoader("kd_server_read", str(path))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("kd_server_read", loader)
    )
    loader.exec_module(module)
    assert module.reexec_argv(["all", "uptime"]) == [
        "/opt/digipaddock/common/bin/kd-cap",
        "run",
        "data",
        "/opt/digipaddock/common/bin/kd-server-read",
        "all",
        "uptime",
    ]
    assert path.read_text(encoding="utf-8").startswith("#!/usr/bin/python3 -I\n")
