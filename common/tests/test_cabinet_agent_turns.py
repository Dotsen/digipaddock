"""agents.turns — the agents' turns over a span for root's kd-alert (KD-9578): a failed session, a missing key and a
sandbox refusal in a finished turn are errors; a finished turn without one is clean; the host's restart is nothing."""

import pytest

from kd import session_config
from kd.cabinet import api
from cabinet_env import CabinetEnv

HOSTED = session_config.HostConfig({"analyst": 1, "dev": 1, "sysadmin": 1}, 600)
REFUSAL = "Exit code 1\nbwrap: Can't create file at /srv/work/.claude/settings.json: Permission denied"


@pytest.fixture
def env(tmp_path):
    e = CabinetEnv(tmp_path)
    api.install_host(e.ctx, lambda: HOSTED)
    return e


def _report(env, *items):
    return env.call("root", {"op": "host.report", "items": list(items)})


def _turn(env, agent, *, ok=True, tool="Bash", output="", error=""):
    """One delivered and started turn of ``agent`` on a new card: a tool call with its result, then its end — or
    the session's failure with ``error``."""
    card = env.card(assignee=f"@{agent}", status="Inbox")
    env.store.edit_card(card.id, None, {"status": "To Do"}, actor="user:owner")
    [command] = env.store.commands(card=card.id)
    session = env.store.session_for(command["thread"], command["agent"])
    env.store.command_state(command["id"], "delivered", session=session["id"])
    sid, cid = session["id"], command["id"]
    _report(
        env,
        {"type": "session", "session": sid, "state": "working"},
        {"type": "turn", "session": sid, "command": cid, "phase": "started"},
    )
    if output:
        _report(
            env,
            {
                "type": "message",
                "session": sid,
                "command": cid,
                "kind": "tool_call",
                "body": "ls",
                "payload": {"tool": tool, "id": "t1"},
            },
            {
                "type": "message",
                "session": sid,
                "command": cid,
                "kind": "tool_result",
                "body": "",
                "payload": {"id": "t1", "ok": ok, "size": len(output)},
                "output": {"text": output, "size": len(output), "truncated": False},
            },
        )
    if error:
        _report(
            env,
            {
                "type": "turn",
                "session": sid,
                "command": cid,
                "phase": "ended",
                "ok": False,
                "error": error,
            },
            {"type": "session", "session": sid, "state": "failed", "error": error},
        )
    else:
        _report(
            env,
            {
                "type": "turn",
                "session": sid,
                "command": cid,
                "phase": "ended",
                "ok": True,
            },
        )


def _turns(env, since="2026-10-14T09:00:00Z", until="2026-10-14T12:00:00Z"):
    return env.call("root", {"op": "agents.turns", "since": since, "until": until})[
        "turns"
    ]


def test_a_refused_bash_a_failed_session_and_a_clean_turn(env):
    env.now = "2026-10-14T10:00:00Z"
    _turn(env, "dev", ok=False, output=REFUSAL)
    env.now = "2026-10-14T10:05:00Z"
    _turn(env, "analyst", error="exit 1")
    env.now = "2026-10-14T10:06:00Z"
    _turn(env, "analyst", error="spawn_failed")
    env.now = "2026-10-14T10:10:00Z"
    _turn(env, "dev", ok=True, output="total 0")
    assert _turns(env) == [
        {"agent": "dev", "at": "2026-10-14T10:00:00Z", "error": "bwrap"},
        {"agent": "analyst", "at": "2026-10-14T10:05:00Z", "error": "exit 1"},
        {"agent": "analyst", "at": "2026-10-14T10:06:00Z", "error": "spawn_failed"},
        {"agent": "dev", "at": "2026-10-14T10:10:00Z", "error": ""},
    ]


def test_only_a_refused_bash_call_with_the_sandbox_line_is_a_sandbox_error(env):
    _turn(
        env, "dev", ok=False, output="grep: no such file"
    )  # a failed command, not the sandbox
    _turn(env, "dev", ok=False, tool="Read", output=REFUSAL)  # not a shell call
    _turn(
        env, "dev", ok=True, output="common/kd/e2e.py:238: bwrap: refused\nbwrap: line"
    )  # the call did not fail
    assert [t["error"] for t in _turns(env)] == ["", "", ""]


def test_the_host_restart_is_no_error_and_no_clean_turn(env):
    _turn(env, "dev", error="host_restart")
    assert _turns(env) == []


def test_a_missing_key_in_the_cabinet_is_an_error(env):
    card = env.card(assignee="@dev", status="Inbox")
    env.store.edit_card(card.id, None, {"status": "To Do"}, actor="user:owner")
    [command] = env.store.commands(card=card.id)
    env.store.command_state(command["id"], "failed", reason="no_key", error="no key")
    assert _turns(env) == [{"agent": "dev", "at": env.now, "error": "no_key"}]


def test_the_span_bounds_the_turns(env):
    env.now = "2026-10-14T08:59:59Z"
    _turn(env, "dev", error="exit 1")
    env.now = "2026-10-14T10:00:00Z"
    _turn(env, "dev", error="exit 2")
    env.now = "2026-10-14T12:00:00Z"
    _turn(env, "dev", error="exit 3")
    assert [t["error"] for t in _turns(env)] == ["exit 2"]
    assert [t["error"] for t in _turns(env, since="2026-10-14T08:00:00Z")] == [
        "exit 1",
        "exit 2",
    ]
    assert _turns(env, since="2026-10-15T00:00:00Z", until="2026-10-15T01:00:00Z") == []


@pytest.mark.parametrize(
    "request_",
    [
        {"since": "2026-10-14 09:00"},
        {"since": "2026-10-14T09:00:00Z", "until": "2026-10-14T08:00:00Z"},
        {"since": "2026-10-13T09:00:00Z", "until": "2026-10-14T10:00:00Z"},
    ],
)
def test_a_bad_span_is_refused(env, request_):
    with pytest.raises(api.ApiError) as exc:
        env.call("root", {"op": "agents.turns", **request_})
    assert exc.value.kind == "invalid"


def _watch(kd_alert, env, tmp_path):
    """One pass of kd-alert's watch against this cabinet, as root at the cabinet's moment; → what it sent."""
    sent = []
    (tmp_path / "pult.env").write_text("x=1")
    kd_alert.watch(
        call=lambda request: env.call("root", request),
        socket_up=lambda: True,
        clock=env.epoch,
        stamp_dir=tmp_path / "run",
        sender=lambda text: sent.append(text) or True,
        base="",
        hostname="stage",
        pult_env=tmp_path / "pult.env",
        token_age=lambda: None,
        failed=lambda unit: False,
    )
    return sent


def _agents_incidents(env):
    found = env.call(
        "root", {"op": "incident.list", "server": "platform", "limit": 500}
    )["items"]
    return [i for i in found if i["key"] == "platform:agents:down"]


def test_two_agents_refused_by_the_sandbox_open_one_incident_in_the_cabinet(
    env, kd_alert, tmp_path
):
    _watch(kd_alert, env, tmp_path)  # the first pass starts at the journal's end
    for minute, agent in ((1, "dev"), (2, "analyst"), (3, "dev"), (4, "analyst")):
        env.now = f"2026-10-14T10:0{minute}:00Z"
        _turn(env, agent, ok=False, output=REFUSAL)
    env.now = "2026-10-14T10:05:00Z"
    sent = _watch(kd_alert, env, tmp_path)
    (incident,) = _agents_incidents(env)
    assert (incident["level"], incident["status"]) == ("crit", "open")
    assert incident["value"] == "@analyst — bwrap ×2; @dev — bwrap ×2"
    env.now = "2026-10-14T10:06:00Z"
    sent += _watch(
        kd_alert, env, tmp_path
    )  # the relay of the new critical incident, once
    assert [t for t in sent if "agents down" in t or "агенты" in t] == [
        f"⚠️ stage\n🔴 {incident['id']} · Платформа · agents down: @analyst — bwrap ×2; @dev — bwrap ×2"
    ]
    env.now = "2026-10-14T10:07:00Z"
    assert _watch(kd_alert, env, tmp_path) == [] and len(_agents_incidents(env)) == 1


def test_errors_of_one_agent_a_clean_turn_after_and_the_host_restart_are_no_alarm(
    env, kd_alert, tmp_path
):
    _watch(kd_alert, env, tmp_path)
    env.now = "2026-10-14T10:01:00Z"
    _turn(env, "dev", error="exit 1")
    _turn(env, "dev", error="spawn_failed")  # one agent down is no alarm
    _turn(env, "analyst", error="exit 1")
    _turn(env, "analyst", ok=False, output=REFUSAL)
    env.now = "2026-10-14T10:02:00Z"
    _turn(env, "analyst", ok=True, output="total 0")  # a clean turn after its errors
    _turn(env, "sysadmin", error="host_restart")
    _turn(
        env, "sysadmin", error="host_restart"
    )  # the host's own stop counts for nothing
    env.now = "2026-10-14T10:03:00Z"
    sent = _watch(kd_alert, env, tmp_path)
    assert _agents_incidents(env) == [] and not [
        t for t in sent if "agents down" in t or "агенты" in t
    ]


def test_only_root_reads_the_turns(env):
    for user in ("digi-cabinet", "digi-analyst"):
        with pytest.raises(api.ApiError) as exc:
            env.call(user, {"op": "agents.turns", "since": "2026-10-14T09:00:00Z"})
        assert exc.value.kind == "refused"
