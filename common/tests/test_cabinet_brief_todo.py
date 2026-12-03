"""A brief written and handed in on a To Do card (KD-9572, stage brief-todo; the brief of KD-9567): the analyst
writes it there, its handoff records the version, the taker is not woken and cannot claim before the approval, the
coordinator proposes it, the approval (or an S size) starts it in place; a person's new card with no agent named
goes to the analyst in To Do."""

import pytest

from kd import session_config
from kd.cabinet import api, autostart, briefs, commands, snapshot, stages, users
from cabinet_env import CabinetEnv

HOSTED = session_config.HostConfig(
    {"analyst": 1, "dev": 2, "boss": 1, "sysadmin": 1}, 600
)
SPECS = {
    "@dev": frozenset({"implementer", "docs"}),
    "@analyst": frozenset({"task-brief"}),
    "@sysadmin": frozenset(),
    "@boss": frozenset(),
}
STAGE = {
    "key": "a",
    "title": "Модель",
    "role": "@dev",
    "spec": "implementer",
    "description": "Схема.",
    "acceptance": ["Тест модели проходит"],
    "depends": [],
    "project": "",
}


@pytest.fixture
def env(tmp_path):
    e = CabinetEnv(tmp_path)
    users.Users(e.store).create(
        "owner", "Владелец", roles=[("owner", "*")], actor="root"
    )
    api.install_host(e.ctx, lambda: HOSTED)
    e.ctx._specs = SPECS
    return e


def owner():
    return api.Principal("user", -1, "owner")


def ordered(env, **over):
    """A To Do card the analyst holds with its brief to write."""
    return env.card(
        **{
            "status": "To Do",
            "assignee": "@analyst",
            "labels": ["spec:task-brief"],
            **over,
        }
    )


def worker(env, op, agent, card_id, **body):
    request = {
        "op": f"worker.{op}",
        "agent": agent,
        "card": card_id,
        "revision": env.store.card(card_id).revision,
        **body,
    }
    return env.call("digi", request)


def write(env, card_id, **more):
    return worker(
        env,
        "edit",
        "analyst",
        card_id,
        description="Цель: отчёт.",
        ac=["Есть отчёт"],
        **more,
    )


def hand_in(env, card_id, size="M"):
    """``kd-task handoff --to @dev --spec implementer --add-label brief-ready --add-label size:<size>``."""
    return worker(
        env,
        "handoff",
        "analyst",
        card_id,
        to="@dev",
        spec="implementer",
        add_label=["brief-ready", f"size:{size}"],
    )["card"]


def reasons(env, card_id, since=frozenset()):
    """Why each command of the card queued after ``since`` would not be delivered now (None — it would)."""
    hosted = lambda agent: True  # noqa: E731
    return {
        (c["agent"], c["kind"]): commands.stale_reason(env.store, c, hosted)
        for c in env.store.commands()
        if c["card"] == card_id and c["id"] not in since
    }


def last_command(env):
    """The commands queued so far: ``reasons`` leaves them out."""
    return frozenset(c["id"] for c in env.store.commands())


def next_of(env, card_id):
    return snapshot.next_step(snapshot.facts(env.ctx, env.store.card(card_id)))


def notices(env, card_id, begin):
    return [
        e["payload"]["key"]
        for e in env.store.events_since(begin)
        if e["kind"] == "notice" and e["card"] == card_id
    ]


# --- criterion 1: the analyst writes the brief in To Do ------------------------------------------------------------
def test_the_analyst_writes_its_to_do_brief_and_nothing_else_does(env):
    card = ordered(env)
    write(env, card.id)
    worker(env, "edit", "analyst", card.id, remove_ac=["1"])
    after = env.store.card(card.id)
    assert (after.status, after.description, after.acceptance) == (
        "To Do",
        "Цель: отчёт.",
        (),
    )
    plain = env.card(
        status="To Do", assignee="@analyst"
    )  # no spec:task-brief: the owner's description
    started = ordered(env, status="In Progress")
    blocked = ordered(env, status="Blocked")
    for refused in (plain, started, blocked):
        with pytest.raises(api.ApiError, match="only on your draft in Inbox"):
            write(env, refused.id)


def test_an_approved_brief_is_not_rewritten_in_to_do(env):
    card = ordered(env)
    write(
        env, card.id, add_label=["brief-ready"]
    )  # the analyst's own version, approved below
    env.store._conn.execute(
        "UPDATE brief_versions SET approved_by='user:owner' WHERE card=?", (card.id,)
    )
    with pytest.raises(api.ApiError, match="only on your draft in Inbox"):
        worker(env, "edit", "analyst", card.id, ac=["Ещё"])


# --- criterion 2: the handoff writes vN; the taker is not woken and cannot claim -----------------------------------
def test_a_handoff_in_to_do_records_the_version_and_holds_the_taker(env):
    card = ordered(env)
    write(env, card.id)
    begin, since = env.store.last_seq(), last_command(env)
    after = hand_in(env, card.id)
    assert (after["status"], after["assignee"]) == ("To Do", "@dev")
    assert "brief-ready" in after["labels"] and "size:M" in after["labels"]
    [v1] = briefs.versions(env.store, card.id)
    assert (v1["version"], v1["approved_by"]) == (1, "")
    assert [
        e["kind"] for e in env.store.events_since(begin) if e["kind"] == "brief.version"
    ] == ["brief.version"]
    assert reasons(env, card.id, since) == {
        ("boss", "signal"): None,
        ("dev", "assigned"): commands.BRIEF_WAITS,
    }
    with pytest.raises(api.ApiError, match="brief v1 waits for its approval"):
        worker(env, "claim", "dev", card.id)


# --- criterion 3: the coordinator proposes it, the approval starts it in place -------------------------------------
def test_the_approval_of_a_to_do_brief_starts_its_taker_in_place(env):
    card = ordered(env)
    write(env, card.id)
    hand_in(env, card.id)
    [held] = [c for c in env.store.commands(card=card.id) if c["agent"] == "dev"]
    env.store.command_state(
        held["id"], "cancelled", reason=commands.BRIEF_WAITS
    )  # the dispatcher held it
    since = last_command(env)
    record = env.store.card(card.id)
    env.call(
        "digi-cabinet",
        {
            "op": "card.promote",
            "card": card.id,
            "revision": record.revision,
            "reason": "ТЗ v1",
        },
    )
    after = env.store.card(card.id)
    assert (after.status, after.assignee) == ("To Do", "@dev")
    assert briefs.latest(env.store, card.id)["approved_by"] == "user:owner"
    assert reasons(env, card.id, since) == {
        ("dev", "assigned"): None
    }  # the approval's own wake
    assert worker(env, "claim", "dev", card.id)["card"]["status"] == "In Progress"


def test_a_handoff_wake_still_queued_goes_with_the_approval(env):
    card = ordered(env)
    write(env, card.id)
    hand_in(env, card.id)
    env.call(
        "digi-cabinet",
        {
            "op": "card.promote",
            "card": card.id,
            "revision": env.store.card(card.id).revision,
            "reason": "ТЗ v1",
        },
    )
    # the approval's wake is the same command as the handoff's queued one: one turn, now deliverable
    assert [r for (agent, _), r in reasons(env, card.id).items() if agent == "dev"] == [
        None
    ]


def test_the_coordinator_is_told_by_the_watch_too(env):
    card = ordered(env)
    write(env, card.id)
    hand_in(env, card.id)
    listed = {
        c["id"]: c for c in env.call("digi-cabinet", {"op": "card.list"})["cards"]
    }
    assert listed[card.id].get("brief_waits") is True
    plain = env.card(
        status="To Do", labels=["brief-ready"]
    )  # a legacy label: no version waits
    listed = {
        c["id"]: c for c in env.call("digi-cabinet", {"op": "card.list"})["cards"]
    }
    assert "brief_waits" not in listed[plain.id]


def test_a_to_do_card_without_a_waiting_brief_is_not_promoted(env):
    card = env.card(status="To Do", labels=["brief-ready"])
    with pytest.raises(api.ApiError, match="waits for no approval"):
        env.call(
            "digi-cabinet",
            {
                "op": "card.promote",
                "card": card.id,
                "revision": card.revision,
                "reason": "x",
            },
        )


def test_the_approval_of_a_to_do_brief_with_stages_makes_the_aggregate(env):
    card = ordered(env)
    write(env, card.id, stages=[STAGE])
    hand_in(env, card.id)
    record = env.store.card(card.id)
    env.call(
        "digi-cabinet",
        {
            "op": "card.promote",
            "card": card.id,
            "revision": record.revision,
            "reason": "go",
        },
    )
    kids = [
        env.store.card(r["child"])
        for r in stages.rows(env.store, card.id)
        if r["child"]
    ]
    assert [(k.status, k.assignee) for k in kids] == [("To Do", "@dev")]
    assert env.store.card(card.id).status == "In Progress"


# --- criterion 4: an S brief in To Do starts by itself ---------------------------------------------------------------
def test_an_s_brief_in_to_do_starts_by_itself(env):
    card = ordered(env)
    write(env, card.id)
    begin, since = env.store.last_seq(), last_command(env)
    after = hand_in(env, card.id, size="S")
    assert (after["status"], after["assignee"]) == ("To Do", "@dev")
    assert briefs.latest(env.store, card.id)["approved_by"] == autostart.ACTOR
    assert notices(env, card.id, begin) == [autostart.STARTED]
    assert reasons(env, card.id, since) == {
        ("boss", "signal"): commands.BRIEF_LEFT_INBOX,
        ("dev", "assigned"): None,
    }


def test_an_s_brief_in_to_do_with_an_exception_waits_for_the_approval(env):
    dep = env.card(status="To Do")
    card = ordered(env, dependencies=[dep.id])
    write(env, card.id)
    begin = env.store.last_seq()
    hand_in(env, card.id, size="S")
    assert not briefs.latest(env.store, card.id)["approved_by"]
    assert notices(env, card.id, begin) == ["notice.brief.size_s_blocked"]
    assert briefs.awaiting(env.store, env.store.card(card.id)) == 1


# --- criterion 5: the snapshot reads a To Do brief as an Inbox one -------------------------------------------------
def test_the_snapshot_of_a_to_do_brief(env):
    card = ordered(env)
    env.store.enqueue(
        {
            "key": "t-q",
            "agent": "analyst",
            "thread": card.thread,
            "card": card.id,
            "kind": "assigned",
            "text": f"[board] {card.id} assigned to you",
        }
    )
    assert next_of(env, card.id)["what"] == "brief_writing"
    write(env, card.id)
    hand_in(env, card.id)
    found = next_of(env, card.id)
    assert (found["what"], found["who"], found["params"]) == (
        "brief_ready",
        "@owner",
        {"version": 1},
    )
    env.call(
        "digi-cabinet",
        {
            "op": "card.promote",
            "card": card.id,
            "revision": env.store.card(card.id).revision,
            "reason": "go",
        },
    )
    assert (
        next_of(env, card.id)["what"] != "brief_ready"
    )  # approved: its taker's run, as any To Do card


# --- the stage's own criterion: a person's card with no agent named, «Разработать ТЗ», claim -----------------------
@pytest.mark.parametrize("named", [{}, {"assignee": ""}])
def test_a_persons_card_with_no_agent_goes_to_the_analyst_in_to_do(env, named):
    made = api.dispatch(
        env.ctx,
        owner(),
        {
            "op": "user.card.create",
            "project": "digipaddock",
            "title": "Отчёт",
            "labels": ["spec:docs", "x"],
            **named,
        },
    )["card"]
    assert (made["status"], made["assignee"]) == ("To Do", "@analyst")
    assert made["labels"] == ["x", "spec:task-brief"]
    [command] = env.store.commands(card=made["id"])
    assert (command["agent"], command["kind"]) == ("analyst", "assigned")
    with pytest.raises(api.ApiError, match="never claimed"):
        worker(env, "claim", "analyst", made["id"])


@pytest.mark.parametrize(
    "project, assignee, expected",
    [
        ("digipaddock", "@dev", "@dev"),  # an agent named: as before
        ("digipaddock", "@owner", "@owner"),  # the owner's own
        ("web", None, "@owner"),  # a project the owner holds keeps its route
    ],
)
def test_a_named_card_or_an_owners_project_stays_in_inbox(
    env, project, assignee, expected
):
    request = {"op": "user.card.create", "project": project, "title": "Отчёт"}
    if assignee is not None:
        request["assignee"] = assignee
    made = api.dispatch(env.ctx, owner(), request)["card"]
    assert (made["status"], made["assignee"]) == ("Inbox", expected)
    assert "spec:task-brief" not in made["labels"]


def root():
    return api.Principal("root", 0, "root")


def test_a_root_card_with_no_agent_goes_to_the_analyst_in_to_do(env):
    """``kd-cabinet create`` without ``-a`` (the owner's session on the host) takes the cabinet's path (KD-9583)."""
    made = api.dispatch(
        env.ctx, root(), {"op": "card.create", "project": "digipaddock", "title": "Отчёт"}
    )["card"]
    assert (made["status"], made["assignee"]) == ("To Do", "@analyst")
    assert made["labels"] == ["spec:task-brief"]
    [command] = env.store.commands(card=made["id"])
    assert (command["agent"], command["kind"]) == ("analyst", "assigned")


@pytest.mark.parametrize(
    "project, assignee, expected",
    [
        ("digipaddock", "@dev", "@dev"),  # ``-a``: the agent named, as before
        ("web", None, "@owner"),  # a project the owner holds keeps its route
    ],
)
def test_a_named_root_card_or_an_owners_project_stays_in_inbox(
    env, project, assignee, expected
):
    request = {"op": "card.create", "project": project, "title": "Отчёт"}
    if assignee is not None:
        request["assignee"] = assignee
    made = api.dispatch(env.ctx, root(), request)["card"]
    assert (made["status"], made["assignee"]) == ("Inbox", expected)
    assert "spec:task-brief" not in made["labels"]


def test_write_the_brief_puts_an_inbox_card_on_the_analyst_in_to_do(env):
    card = env.card(status="Inbox", assignee="@dev")
    api.dispatch(
        env.ctx,
        owner(),
        {
            "op": "user.card.act",
            "card": card.id,
            "action": "brief",
            "revision": card.revision,
        },
    )
    after = env.store.card(card.id)
    assert (after.status, after.assignee, after.labels) == (
        "To Do",
        "@analyst",
        ("spec:task-brief",),
    )
