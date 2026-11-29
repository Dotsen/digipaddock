"""The platform's own alerts as incidents P-n of the server «platform» (KD-9496)."""

import io
import json
import sys
from pathlib import Path

import pytest

from kd.cabinet import api, commands, notify, platform_incidents, waits

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cabinet_env import CabinetEnv  # noqa: E402

AT = "2026-10-14T10:00:00Z"


@pytest.fixture
def env(tmp_path):
    e = CabinetEnv(tmp_path)
    e.users.create("owner", "Владелец", roles=[("owner", "*")], actor="root")
    return e


def unit_item(item="u1", unit="digipaddock-board-sync.service", level="crit", at=AT, value="kd-board: сбой"):
    return {"key": item, "kind": "open", "problem": {
        "key": f"platform:unit:{unit}", "server": "platform", "check": "unit", "subject": unit, "level": level,
        "value": value, "text": f"⚠️ stage · сбой {unit}: {value}", "opened_at": at}}


def owner(env, request):
    return api.dispatch(env.ctx, api.Principal("user", -1, "owner"), request)


def push(env, *items, user="root"):
    return env.call(user, {"op": "monitor.push", "items": list(items)})["results"]


def cards_of(env, n):
    return [r[0] for r in env.store._conn.execute("SELECT card FROM incident_cards WHERE incident=?", (n,))]


def commands_of(env, card):
    return [dict(r) for r in env.store._conn.execute("SELECT agent, kind, key FROM commands WHERE card=?", (card,))]


def repeat_lines(env, card):
    thread = env.store.card(card).thread
    return [json.loads(r[0]) for r in env.store._conn.execute(
        "SELECT payload FROM messages WHERE thread=? AND kind='notice'", (thread,))]


# --- AC1: a failed unit opens its P-n with a card for the coordinator ----------------------------------
def test_a_failed_unit_opens_a_platform_incident_with_its_card_for_the_coordinator(env):
    (result,) = push(env, unit_item())
    assert result["new"] is True
    n = result["incident"]
    row = env.store._conn.execute("SELECT * FROM incidents WHERE n=?", (n,)).fetchone()
    assert (row["server"], row["check"], row["subject"], row["level"]) == (
        "platform", "unit", "digipaddock-board-sync.service", "crit")
    (card_id,) = cards_of(env, n)
    card = env.store.card(card_id)
    assert (card.project, card.assignee, card.status) == ("digipaddock-deploy", "@boss", "Inbox")
    assert set(card.labels) >= {f"P-{n}", "monitor:platform"}
    assert env.store._conn.execute("SELECT card FROM incident_primary WHERE incident=?", (n,)).fetchone()[0] == card_id
    assert commands_of(env, card_id) == [{"agent": "boss", "kind": "assigned", "key": f"incident:{n}:{card_id}"}]
    page = env.call("root", {"op": "incident.get", "incident": f"P-{n}"})
    assert page["incident"]["assignee"] == "@boss" and [c["id"] for c in page["cards"]] == [card_id]
    assert page["incident"]["delivery"]["state"] == "queued"


def test_a_platform_incident_never_wakes_the_sysadmin(env):
    (result,) = push(env, unit_item())
    agents = {r[0] for r in env.store._conn.execute("SELECT agent FROM commands")}
    assert agents == {"boss"}
    with pytest.raises(Exception) as refused:
        owner(env, {"op": "incident.handoff", "incident": f"P-{result['incident']}", "project": "admin"})
    assert "platform" in str(refused.value)


# --- AC2: a repeat is the same P-n and a line of its card ----------------------------------------------
def test_a_repeat_while_open_is_the_same_incident_and_a_line_of_its_card_and_a_new_one_after_closing(env):
    (first,) = push(env, unit_item("u1"))
    n = first["incident"]
    (card_id,) = cards_of(env, n)
    env.now = "2026-10-14T10:05:00Z"
    (again,) = push(env, unit_item("u2", at="2026-10-14T10:05:00Z", value="kd-board: снова"))
    assert again == {"key": "u2", "incident": n, "new": False}
    assert cards_of(env, n) == [card_id] and env.store._conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 1
    row = env.store._conn.execute("SELECT repeats, last_seen, value FROM incidents WHERE n=?", (n,)).fetchone()
    assert tuple(row) == (1, "2026-10-14T10:05:00Z", "kd-board: снова")
    (line,) = repeat_lines(env, card_id)
    assert line["key"] == "notice.platform.repeat" and line["params"]["id"] == f"P-{n}"
    # a third failure within the hour moves the P-n but writes no second line
    env.now = "2026-10-14T10:10:00Z"
    push(env, unit_item("u3", at="2026-10-14T10:10:00Z"))
    assert len(repeat_lines(env, card_id)) == 1
    env.now = "2026-10-14T11:11:00Z"
    push(env, unit_item("u4", at="2026-10-14T11:11:00Z"))
    assert len(repeat_lines(env, card_id)) == 2
    push(env, {"key": "r", "kind": "resolve", "problem_key": "platform:unit:digipaddock-board-sync.service",
               "at": "2026-10-14T11:20:00Z"})
    env.now = "2026-10-14T11:30:00Z"
    (fresh,) = push(env, unit_item("u5", at="2026-10-14T11:30:00Z"))
    assert fresh["new"] is True and fresh["incident"] != n
    assert len(cards_of(env, fresh["incident"])) == 1 and cards_of(env, fresh["incident"]) != [card_id]


def test_a_higher_level_on_repeat_is_a_worse_incident(env):
    item = unit_item("t1", level="warn")
    item["problem"].update(key="platform:token:claude", check="token", subject="claude")
    (first,) = push(env, item)
    worse = unit_item("t2", level="crit")
    worse["problem"].update(key="platform:token:claude", check="token", subject="claude")
    push(env, worse)
    row = env.store._conn.execute("SELECT level, max_level FROM incidents WHERE n=?", (first["incident"],)).fetchone()
    assert tuple(row) == ("crit", "crit")
    kinds = [r[0] for r in env.store._conn.execute(
        "SELECT kind FROM events WHERE kind LIKE 'incident.%' AND json_extract(payload, '$.incident')=? ORDER BY seq",
        (first["incident"],))]
    assert kinds == ["incident.opened", "incident.assigned", "incident.worse"]


# --- AC3: the monitor's fallback and a release close with their card -------------------------------------
@pytest.mark.parametrize("status, extra", [("Done", {}), ("Cancelled", {"outcome": "cancelled"})])
def test_the_fallback_closes_when_its_card_is_closed(env, status, extra):
    commands.install(env.store, lambda agent: True, pipeline=waits.hook(env.ctx))
    item = unit_item("f1")
    item["problem"].update(key="platform:monitor:fallback", check="monitor", subject="fallback")
    (result,) = push(env, item)
    (card_id,) = cards_of(env, result["incident"])
    env.store.edit_card(card_id, None, {"status": status, **extra}, actor="user:owner")
    row = env.store._conn.execute("SELECT status, resolution FROM incidents WHERE n=?", (result["incident"],)).fetchone()
    assert tuple(row) == ("resolved", "close")


def test_a_unit_incident_stays_open_when_its_card_is_closed(env):
    commands.install(env.store, lambda agent: True, pipeline=waits.hook(env.ctx))
    (result,) = push(env, unit_item())
    (card_id,) = cards_of(env, result["incident"])
    env.store.edit_card(card_id, None, {"status": "Done"}, actor="user:owner")
    status = env.store._conn.execute("SELECT status FROM incidents WHERE n=?", (result["incident"],)).fetchone()[0]
    assert status == "open"  # kd-alert's watch closes it when the unit runs again


def test_a_release_without_a_card_is_a_platform_incident_and_closes_with_its_card(env):
    commands.install(env.store, lambda agent: True, pipeline=waits.hook(env.ctx))
    out = env.call("root", {"op": "notice.post", "source": "release", "level": "critical",
                            "key": "notice.release.degraded", "params": {"rev": "abc1234", "failed": "e2e", "why": "x"}})
    n = out["incident"]
    row = env.store._conn.execute("SELECT key, server, level FROM incidents WHERE n=?", (n,)).fetchone()
    assert tuple(row) == ("platform:release:abc1234", "platform", "crit")
    assert env.store._conn.execute("SELECT COUNT(*) FROM events WHERE kind='notice'").fetchone()[0] == 0
    (card_id,) = cards_of(env, n)
    env.store.edit_card(card_id, None, {"status": "Done"}, actor="user:owner")
    assert env.store._conn.execute("SELECT status FROM incidents WHERE n=?", (n,)).fetchone()[0] == "resolved"


def test_a_healthy_release_and_a_release_on_its_card_stay_notices(env):
    env.call("root", {"op": "notice.post", "source": "release", "level": "info", "key": "notice.release.healthy",
                      "params": {"rev": "abc1234", "checks": "health"}})
    card = env.card()
    env.call("root", {"op": "notice.post", "source": "release", "level": "critical", "card": card.id,
                      "key": "notice.release.degraded", "params": {"rev": "abc1234", "failed": "e2e", "why": "x"}})
    assert env.store._conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 0
    assert env.store._conn.execute("SELECT COUNT(*) FROM events WHERE kind='notice'").fetchone()[0] == 2


# --- AC6: the monitor's sync leaves them alone ------------------------------------------------------------
def test_the_monitors_full_sync_neither_changes_nor_closes_a_platform_incident(env):
    (result,) = push(env, unit_item())
    before = dict(env.store._conn.execute("SELECT * FROM incidents WHERE n=?", (result["incident"],)).fetchone())
    push(env, {"key": "s1", "kind": "sync", "at": "2026-10-14T13:05:00+03:00",
               "servers": [{"alias": "node-a", "host": "a"}, {"alias": "platform", "host": "x"}],
               "checks": [{"server": "platform", "check": "unit", "rows": [
                   {"subject": "digipaddock-board-sync.service", "level": "crit", "value": "other"}]}]},
         user="digi-sysadmin")
    after = dict(env.store._conn.execute("SELECT * FROM incidents WHERE n=?", (result["incident"],)).fetchone())
    assert after == before
    assert [r[0] for r in env.store._conn.execute("SELECT alias FROM servers")] == ["node-a"]
    acks = env.call("digi-sysadmin", {"op": "incident.list", "status": "active"})["items"]
    assert [i["server"] for i in acks] == ["platform"]  # the monitor reads it, its own problems never match it


# --- AC8: «Mute» and «Acknowledge» silence a platform incident's pushes, a worse level too ---------------
def pushes(env):
    n = notify.Notifier(env.store, env.users, None)
    n.store.set_state(notify.CURSOR, 0)
    n.catch_up()
    return [dict(r) for r in env.store._conn.execute("SELECT kind, url FROM notifications")]


def token_item(item, level):
    out = unit_item(item, level=level)
    out["problem"].update(key="platform:token:claude", check="token", subject="claude")
    return out


def test_a_new_critical_platform_incident_is_pushed(env):
    (result,) = push(env, unit_item())
    assert {"kind": "incident.critical", "url": f"/incidents/P-{result['incident']}"} in pushes(env)


@pytest.mark.parametrize("how", ["ack", "mute"])
def test_a_quiet_platform_incident_is_not_pushed_even_when_it_gets_worse(env, how):
    (result,) = push(env, token_item("t1", "warn"))
    pid = f"P-{result['incident']}"
    request = {"op": f"incident.{how}", "incident": pid, **({"until": "2026-10-15T10:00:00Z"} if how == "mute" else {})}
    owner(env, request)
    n = notify.Notifier(env.store, env.users, None)
    n.store.set_state(notify.CURSOR, env.store.last_seq())
    push(env, token_item("t2", "crit"))
    n.catch_up()
    assert [r[0] for r in env.store._conn.execute("SELECT kind FROM notifications")] == []


def test_after_the_mute_a_platform_incident_is_pushed_again(env):
    (result,) = push(env, token_item("t1", "warn"))
    pid = f"P-{result['incident']}"
    owner(env, {"op": "incident.mute", "incident": pid, "until": "2026-10-14T11:00:00Z"})
    n = notify.Notifier(env.store, env.users, None)
    n.store.set_state(notify.CURSOR, env.store.last_seq())
    env.now = "2026-10-14T11:01:00Z"
    push(env, token_item("t2", "crit"))
    n.catch_up()
    assert [r[0] for r in env.store._conn.execute("SELECT kind FROM notifications")] == ["incident.critical"]


def test_a_notice_without_a_card_leads_to_the_feed(env):
    env.call("root", {"op": "notice.post", "source": "watch", "level": "warn", "key": "notice.watch.recovered",
                      "params": {}})
    assert pushes(env) == [{"kind": "notice.warn", "url": "/feed"}]


# --- AC1 + AC4 end to end: kd-alert with a journal, the cabinet, kd-alert --watch ---------------------------
def _alert(kd_alert, env, tmp_path, sent, now=None):
    root = env.client("root")

    def opener(item):
        (result,) = root.call({"op": "monitor.push", "items": [item]})["results"]
        return None if result.get("error") else result

    pult = tmp_path / "pult.env"
    pult.write_text("x=1")
    return kd_alert.main(["digipaddock-board-sync"], journal=lambda unit, inv=None: "kd-board: кабинет недоступен\n",
                         clock=lambda: now or env.epoch(), stamp_dir=tmp_path / "run", sender=sent.append,
                         poster=lambda *a: True, opener=opener, link=lambda: "", hostname="stage", env={},
                         pult_env=pult, stderr=io.StringIO())


def _watch(kd_alert, env, tmp_path, sent):
    root = env.client("root")
    return kd_alert.watch(call=root.call, socket_up=lambda: True, clock=env.epoch, stamp_dir=tmp_path / "run",
                          sender=lambda text: sent.append(text) or True, base="https://cabinet.example",
                          hostname="stage", pult_env=tmp_path / "pult.env", stderr=io.StringIO(),
                          token_age=lambda: None, failed=lambda unit: True)


def test_kd_alert_opens_the_incident_and_its_card_and_the_watch_sends_one_telegram(env, kd_alert, tmp_path):
    sent = []
    _watch(kd_alert, env, tmp_path, sent)  # the watch's first pass starts at the journal's end
    assert _alert(kd_alert, env, tmp_path, sent) == 0
    (row,) = env.store._conn.execute("SELECT * FROM incidents WHERE server='platform'").fetchall()
    assert (row["key"], row["level"]) == ("platform:unit:digipaddock-board-sync.service", "crit")
    (card_id,) = cards_of(env, row["n"])
    assert env.store.card(card_id).assignee == "@boss" and sent == []
    env.now = "2026-10-14T10:01:00Z"
    _alert(kd_alert, env, tmp_path, sent)  # the same failure again: the same P-n
    _watch(kd_alert, env, tmp_path, sent)
    (text,) = sent
    assert text.endswith(f"https://cabinet.example/incidents/P-{row['n']}") and "Платформа" in text
    assert env.store._conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 1


def test_the_platform_constants_agree():
    from kd.cabinet import incidents

    assert platform_incidents.SERVER == incidents.PLATFORM == notify.PLATFORM == "platform"
