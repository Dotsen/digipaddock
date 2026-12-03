"""The owner's own Inbox cards nothing moved for days (KD-9577): the inbox's block, its actions and its badge."""

import json

import pytest
from web_env import WebEnv

from kd.cabinet import api, decisions, defers, owner_inbox

OLD, NOW = (
    "2026-10-01T08:00:00Z",
    "2026-10-08T09:00:00Z",
)  # a week apart; the rule's threshold is 3 days


def _env(tmp_path, enabled: bool):
    w = WebEnv(tmp_path)
    w.users.create("owner", "Владелец", roles=[("owner", "*")], actor="root")
    w.users.create("anna", "Анна", roles=[("partner", ["web"])], actor="root")
    # the rule ships off (the owner's word of 03.12.2026); the block's tests turn it on in their own copy
    data = json.loads(owner_inbox.WATCH.read_text(encoding="utf-8"))
    data["rules"]["owner_inbox_stale"]["enabled"] = enabled
    (tmp_path / "watch.json").write_text(json.dumps(data), encoding="utf-8")
    w.env.ctx.watch_config = str(tmp_path / "watch.json")
    return w


@pytest.fixture
def w(tmp_path):
    return _env(tmp_path, True)


def test_the_block_is_empty_while_the_rule_is_off(tmp_path):
    shipped = json.loads(owner_inbox.WATCH.read_text(encoding="utf-8"))["rules"][
        "owner_inbox_stale"
    ]
    assert shipped["enabled"] is False
    w = _env(tmp_path, False)
    w.env.now = OLD
    _owner_card(w)
    w.env.now = NOW
    w.login()
    inbox = _inbox(w)
    assert inbox["stale"] == [] and inbox["stale_days"] == 0
    assert api.inbox_count(w.env.ctx, api.Principal("user", -1, "owner")) == 0


def _owner_card(w, **over):
    return w.env.card(**{"status": "Inbox", "assignee": "@owner", **over})


def _inbox(w, client=None):
    return (client or w.client).get("/api/inbox").json()


def _stale(w, client=None):
    return [c["id"] for c in _inbox(w, client)["stale"]]


def test_the_block_holds_only_the_owners_still_cards(w):
    w.env.now = OLD
    still = _owner_card(w, title="Старая")
    routed_to_owner = _owner_card(w, project="web", title="Своя")
    edited = _owner_card(w)
    commented = _owner_card(w)
    asked = _owner_card(w)
    agents = w.env.card(status="Inbox", assignee="@dev")
    w.env.now = "2026-10-07T08:00:00Z"
    w.env.store.edit_card(
        edited.id, None, {"title": "Переписана"}, actor="user:owner"
    )  # an edit moves it
    # a comment is a message: it does not move the card
    w.env.store.edit_card(
        commented.id,
        None,
        {"comment": {"text": "[boss] ждёт", "author": "agent:boss"}},
        actor="agent:boss",
    )
    decisions.Decisions(w.env.store).open(
        "question",
        card=asked.id,
        payload={"text": "Что делаем?"},
        requested_by="agent:dev",
        now=w.env.now,
    )  # waits for his answer
    w.env.now = NOW
    fresh = _owner_card(w)
    w.login()
    inbox = _inbox(w)
    assert [c["id"] for c in inbox["stale"]] == [
        still.id,
        routed_to_owner.id,
        commented.id,
    ]
    assert inbox["stale_days"] == 3
    assert (
        fresh.id not in _stale(w)
        and agents.id not in _stale(w)
        and edited.id not in _stale(w)
    )
    by_id = {c["id"]: c for c in inbox["stale"]}
    assert by_id[still.id]["title"] == "Старая"
    # «To Do» hands the card to its project's agent; a project routed to the owner has none to offer
    assert [
        (a["id"], a["agent"], a["enabled"]) for a in by_id[still.id]["actions"]
    ] == [("start", "@dev", True), ("brief", "@analyst", True)]
    assert [a["id"] for a in by_id[routed_to_owner.id]["actions"]] == ["brief"]
    # the badge counts the block too
    assert (
        api.inbox_count(w.env.ctx, api.Principal("user", -1, "owner")) == 4
    )  # + the question
    # the block is of those who may move the cards: a partner who only reads them has none
    anna = w.other_client()
    w.login("anna", client=anna)
    assert _stale(w, anna) == []


def test_an_edit_with_a_comment_moves_the_card_a_comment_alone_does_not(w):
    w.env.now = OLD
    alone, with_fields = _owner_card(w), _owner_card(w)
    w.env.now = "2026-10-07T08:00:00Z"
    note = {"text": "[owner] уточнил", "author": "user:owner"}
    w.env.store.edit_card(alone.id, None, {"comment": note}, actor="user:owner")
    w.env.store.edit_card(
        with_fields.id,
        None,
        {"title": "Уточнена", "labels": ["P-1"], "comment": note},
        actor="user:owner",
    )
    w.env.now = NOW
    records = {
        c["id"]: c
        for c in w.env.call("root", {"op": "card.list", "status": "Inbox"})["cards"]
    }
    assert (
        records[alone.id]["edited"] == ""
        and records[with_fields.id]["edited"] == "2026-10-07T08:00:00Z"
    )
    w.login()
    assert _stale(w) == [alone.id]


def test_each_button_does_its_own_and_the_card_leaves_the_block(w):
    w.env.now = OLD
    started, briefed, put_off, cancelled = (_owner_card(w) for _ in range(4))
    w.env.now = NOW
    w.login()
    cards = {c["id"]: c for c in _inbox(w)["stale"]}
    assert set(cards) == {started.id, briefed.id, put_off.id, cancelled.id}

    r = w.client.post(
        f"/api/cards/{started.id}/act",
        headers=w.headers(),
        json={"action": "start", "revision": cards[started.id]["revision"]},
    )
    card = r.json()["card"]
    assert r.status_code == 200 and (card["status"], card["assignee"]) == (
        "To Do",
        "@dev",
    )

    r = w.client.post(
        f"/api/cards/{briefed.id}/act",
        headers=w.headers(),
        json={"action": "brief", "revision": cards[briefed.id]["revision"]},
    )
    card = r.json()["card"]
    assert r.status_code == 200 and (card["status"], card["assignee"]) == (
        "To Do",
        "@analyst",
    )
    assert "spec:task-brief" in card["labels"]

    # «+3 days» sends the moment itself; «a date» the page's local moment
    r = w.client.post(
        f"/api/cards/{put_off.id}/defer",
        headers=w.headers(),
        json={"until": "2026-10-11T09:00:00.000Z"},
    )
    assert r.status_code == 200
    assert defers.active_map(w.env.store)[put_off.id]["until"] == "2026-10-11T09:00:00Z"

    r = w.client.patch(
        f"/api/cards/{cancelled.id}",
        headers=w.headers(),
        json={
            "revision": cards[cancelled.id]["revision"],
            "changes": {"status": "Cancelled"},
            "override_reason_code": "not_relevant",
        },
    )
    assert r.status_code == 200 and r.json()["status"] == "Cancelled"

    assert _stale(w) == []
