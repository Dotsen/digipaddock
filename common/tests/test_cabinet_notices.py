"""notices — what root services and executors used to tell the owner in the Pult, now in the cabinet:
a thread message on a card or a feed event, a catalog key with parameters, pushed by level."""

import pytest
from cabinet_env import CabinetEnv

from kd.cabinet import api, i18n, notices, notify, view
from kd.cabinet import client as cabinet_client


@pytest.fixture
def env(tmp_path):
    env = CabinetEnv(tmp_path)
    env.users.create("owner", "Владелец", roles=[("owner", "*")], actor="root", language="ru",
                     timezone="Etc/GMT-3")
    env.users.create("vera", "Вера", roles=[("viewer", ["digipaddock"])], actor="root", language="ru",
                     timezone="Etc/GMT-3")
    env.users.create("anna", "Анна", roles=[("partner", ["digipaddock"])], actor="root", language="en",
                     timezone="Asia/Dubai")
    return env


def _notice(**over):
    request = {"op": "notice.post", "source": "watch", "level": "warn", "key": "notice.watch.recovered", "params": {}}
    request.update(over)
    return request


def _exec_result(card):
    params = {"agent": "@sysadmin", "server": "node-a", "duration": "1,5", "command": "uptime"}
    return _notice(source="exec", level="info", key="notice.exec.result", params=params, card=card)


def _code(env, user, request):
    with pytest.raises(api.ApiError) as exc:
        env.call(user, request)
    return exc.value.kind


def test_root_posts_a_cardless_notice_as_a_feed_event(env):
    before = env.store.last_seq()
    out = env.call("root", _notice())
    (event,) = env.store.events_since(before)
    assert event["kind"] == "notice" and event["card"] == "" and event["actor"] == "system:watch"
    assert event["payload"] == {"source": "watch", "level": "warn", "key": "notice.watch.recovered", "params": {}}
    assert out == {"ok": True, "event": event["seq"], "message": None}


def _person(user):
    return api.Principal("user", -1, user)


def test_the_platforms_alerts_are_no_list_of_notices_any_more(env):
    """KD-9496: the platform's alerts are incidents P-n; the incidents page reads no notices."""
    assert "notice.list" not in api.OPS
    with pytest.raises(api.ApiError) as exc:
        api.dispatch(env.ctx, _person("owner"), {"op": "notice.list"})
    assert exc.value.kind in ("invalid", "unknown", "not_found")


def test_a_card_notice_is_a_thread_message_and_one_event(env):
    card = env.card(project="admin", assignee="@sysadmin")
    before = env.store.last_seq()
    out = env.call("digi-exec", _exec_result(card.id))
    (message,) = [m for m in env.store.thread_messages(card.thread, 0) if m["kind"] == "notice"]
    assert message["author"] == "system:exec" and message["seq"] == out["message"]
    assert message["payload"]["level"] == "info" and message["payload"]["source"] == "exec"
    assert view.message_text(message) == "✅ @sysadmin · node-a · код 0, 1,5 с: uptime"
    events = env.store.events_since(before)
    assert [e["kind"] for e in events].count("notice") == 1
    added = [e for e in events if e["kind"] == "message.added"]
    assert len(added) == 1 and added[0]["payload"]["via"] == "notice"


def test_exec_and_forge_post_only_their_source_on_a_card(env):
    card = env.card()
    assert _code(env, "digi-exec", _notice(source="alert", card=card.id)) == "refused"
    assert _code(env, "digi-exec", _exec_result("")) in ("refused", "invalid")
    request = _notice(source="forge", level="critical", key="notice.forge.merge_refused",
                      params={"why": "x"}, card=card.id)
    assert _code(env, "digi-forge", request) == "refused"
    assert _code(env, "digi", _notice()) == "refused"  # the base user's executors post nothing of the kind
    request.update(level="warn")
    assert env.call("digi-forge", request)["message"] is not None


def test_a_notice_on_a_missing_card_is_not_found(env):
    assert _code(env, "digi-exec", _exec_result("KD-999")) == "not_found"


def test_unknown_key_or_large_params_are_refused(env):
    assert _code(env, "root", _notice(key="notice.watch.nothing")) == "invalid"
    assert _code(env, "root", _notice(key="push.digest.title")) == "invalid"
    assert _code(env, "root", _notice(params={f"p{i}": "x" for i in range(17)})) == "invalid"
    assert _code(env, "root", _notice(params={"lines": "x" * 2001})) == "invalid"
    assert _code(env, "root", _notice(params={"lines": ["x"]})) == "invalid"
    assert _code(env, "root", _notice(level="loud")) == "invalid"
    assert _code(env, "root", _notice(source="usage")) == "refused"


def test_principal_of_knows_the_forge_user(env):
    assert env.principal("digi-forge").kind == "forge"


def test_forge_reads_nothing_of_the_board(env):
    card = env.card()
    for request in ({"op": "card.list"}, {"op": "card.get", "card": card.id},
                    {"op": "thread.messages", "card": card.id}, {"op": "session.list"}):
        assert _code(env, "digi-forge", request) == "refused", request


def test_cardless_notice_is_seen_only_with_settings(env):
    env.call("root", _notice())
    owner = api.event_filter(env.ctx, api.Principal("user", -1, "owner"))(env.store.events_since(0))
    vera = api.event_filter(env.ctx, api.Principal("user", -1, "vera"))(env.store.events_since(0))
    assert [e["kind"] for e in owner].count("notice") == 1
    assert [e["kind"] for e in vera].count("notice") == 0


def test_post_notice_never_raises(env, capsys):
    assert cabinet_client.post_notice("watch", "warn", "notice.watch.recovered", {}, client=env.client("root"))

    class Down:
        def call(self, request):
            raise cabinet_client.CabinetError("unavailable", "no socket")

    assert cabinet_client.post_notice("watch", "warn", "notice.watch.recovered", {}, client=Down()) is False
    assert "kd-notice" in capsys.readouterr().err


def test_post_notice_tells_a_key_the_cabinet_does_not_know_yet(env, capsys):
    """KD-9580: a release switches the code before the cabinet restarts on it — the old cabinet refuses a new
    notice key; that is None, not a failure (the caller tries again), and still a stderr line."""
    assert cabinet_client.UNKNOWN_NOTICE_KEY == notices.UNKNOWN_KEY
    assert cabinet_client.post_notice("watch", "warn", "notice.watch.nothing", {}, client=env.client("root")) is None
    assert "notice.watch.nothing" in capsys.readouterr().err
    # any other refusal stays a failure
    assert cabinet_client.post_notice("watch", "loud", "notice.watch.recovered", {}, client=env.client("root")) is False


# --- push -------------------------------------------------------------------------------------------------------


def _rows(env, n):
    ids = n.on_event(env.store.events_since(0)[-1])
    return [env.store.notification(i) for i in ids]


def _last_notice(env):
    return [e for e in env.store.events_since(0) if e["kind"] == "notice"][-1]


def test_critical_notice_pushes_now_even_in_quiet_hours(env):
    n = notify.Notifier(env.store, env.users, None)
    env.users.set_prefs("owner", {"quiet": "22:00-08:00"})
    env.now = "2026-10-14T20:30:00Z"  # 23:30 UTC3
    params = {"host": "stage", "unit": "digipaddock-cabinet.service", "reason": "kd-cabinet: boom"}
    env.call("root", _notice(source="alert", level="critical", key="notice.alert.unit", params=params))
    ids = n.on_event(_last_notice(env))
    (row,) = [env.store.notification(i) for i in ids]
    # a notice without a card leads to the feed (the platform's own alerts are incidents P-n)
    assert row["user"] == "owner" and row["due"] == env.now and row["url"] == notify.FEED_URL == "/feed"
    assert row["title"] == i18n.t("ru", "push.notice.critical", card="")
    assert row["body"] == i18n.t("ru", "notice.alert.unit", **params)


def test_the_owners_inbox_reminder_leads_to_the_inbox(env):
    """KD-9577: the daily reminder of his still Inbox cards opens the inbox, where each card has its actions."""
    n = notify.Notifier(env.store, env.users, None)
    params = {"count": 2, "days": 3, "cards": "KD-1, KD-2"}
    env.call("root", _notice(key="notice.watch.owner_inbox", params=params))
    (row,) = [env.store.notification(i) for i in n.on_event(_last_notice(env))]
    assert row["url"] == "/inbox" and row["body"] == i18n.t("ru", "notice.watch.owner_inbox", **params)
    assert "KD-1, KD-2" in row["body"] and "«Входящих»" in row["body"]


def test_a_batched_platform_notice_is_no_line_of_the_monitors_batch(env):
    """The monitor's batch is of incidents P-n; an alert set to "every 30 minutes" joins the plain one."""
    n = notify.Notifier(env.store, env.users, None)
    env.users.set_prefs("owner", {"notice.warn": "batch"})
    env.call("root", _notice())
    ids = n.on_event(_last_notice(env))
    (row,) = [env.store.notification(i) for i in ids]
    assert row["kind"] == "batch" and row["tag"] == "batch" and row["url"] == notify.FEED_URL
    assert row["title"] == i18n.t("ru", "push.batch.title", count=1)


def test_warn_card_notice_pushes_to_controllers_of_the_project(env):
    n = notify.Notifier(env.store, env.users, None)
    card = env.card()
    env.call("digi-forge", _notice(source="forge", key="notice.forge.merge_refused", params={"why": "no approve"},
                                  card=card.id))
    ids = n.on_event(_last_notice(env))
    rows = [env.store.notification(i) for i in ids]
    assert [r["user"] for r in rows] == ["owner"]  # vera reads the card, anna may not control agents
    assert rows[0]["tag"] == "notice:forge" and rows[0]["url"].endswith(card.id)
    assert rows[0]["title"] == i18n.t("ru", "push.notice.warn", card=f" · {card.id}")


def test_info_notice_stays_in_the_feed(env):
    n = notify.Notifier(env.store, env.users, None)
    card = env.card(project="admin", assignee="@sysadmin")
    env.call("digi-exec", _exec_result(card.id))
    assert n.on_event(_last_notice(env)) == []
    assert notify.full_prefs({})["notice.info"] == "feed"
    assert notify.full_prefs({})["notice.warn"] == "now"


def test_root_posts_release_notices_on_a_card(env):
    """The health check of a release speaks as the root source ``release``."""
    card = env.card()
    out = env.call("root", {"op": "notice.post", "source": "release", "level": "critical",
                            "key": "notice.release.degraded", "card": card.id,
                            "params": {"rev": "abc1234", "failed": "cabinet_schema", "why": "schema 28 served"}})
    (message,) = [m for m in env.store.thread_messages(card.thread, 0) if m["kind"] == "notice"]
    assert message["author"] == "system:release" and message["seq"] == out["message"]
    assert "abc1234" in view.message_text(message) and "cabinet_schema" in view.message_text(message)
    env.call("root", {"op": "notice.post", "source": "release", "level": "info", "key": "notice.release.healthy",
                      "card": card.id, "params": {"rev": "abc1234", "checks": "session_host, nginx"}})
    with pytest.raises(api.ApiError, match="does not post"):
        env.call("digi-exec", {"op": "notice.post", "source": "release", "level": "info",
                              "key": "notice.release.healthy", "card": card.id, "params": {"rev": "a", "checks": ""}})
