"""The sysadmin hands its card in — Review or Done, by ``kd-work finish`` or ``kd-task edit --status`` — only with
its final summary, on the card already or in the same edit (KD-9540); other agents hand in as before."""

import pytest
from cabinet_env import CabinetEnv

from kd import session_config
from kd.cabinet import api, defers
from test_cabinet_outcomes import DEV, begin, end, finish, outcome_of, refused

NO_SUMMARY = "has no final summary"


@pytest.fixture
def cab(tmp_path):
    env = CabinetEnv(tmp_path)
    api.install_host(
        env.ctx,
        lambda: session_config.HostConfig(
            {"boss": 1, "dev": 1, "analyst": 1, "sysadmin": 1}
        ),
    )
    env.store.update_project("admin", actor="root", done_by="sysadmin")
    return env


def card(cab, assignee="@sysadmin", project="admin", status="In Progress"):
    return cab.store.create_card(
        {
            "title": "Fix nginx",
            "project": project,
            "status": status,
            "assignee": assignee,
            "created_by": "@owner",
        },
        actor="user:owner",
    )


def edit(cab, record, agent="sysadmin", **body):
    return cab.call(
        DEV, {"op": "worker.edit", "agent": agent, "card": record.id, **body}
    )


def edit_refused(cab, record, **body) -> str:
    with pytest.raises(api.ApiError) as exc:
        edit(cab, record, **body)
    assert exc.value.kind == "refused", exc.value
    return str(exc.value)


@pytest.mark.parametrize("outcome", ["review", "done"])
def test_finish_without_a_summary_is_refused(cab, outcome):
    record = card(cab)
    begin(cab, record, agent="sysadmin")
    why = refused(cab, record, agent="sysadmin", outcome=outcome, note="исправлено")
    assert f"{record.id} {NO_SUMMARY}" in why and "--final-summary" in why
    assert cab.store.card(record.id).status == "In Progress"


@pytest.mark.parametrize("outcome, status", [("review", "Review"), ("done", "Done")])
def test_finish_with_a_summary_hands_in(cab, outcome, status):
    record = card(cab)
    command, session = begin(cab, record, agent="sysadmin")
    edit(cab, record, final_summary="nginx перезапущен, сайт отвечает 200")
    finish(cab, record, agent="sysadmin", outcome=outcome, note="исправлено")
    end(cab, command, session)
    assert (
        cab.store.card(record.id).status == status
        and outcome_of(cab, command)["state"] == "final"
    )


@pytest.mark.parametrize("status", ["Review", "Done"])
def test_edit_status_without_a_summary_is_refused(cab, status):
    record = card(cab)
    assert NO_SUMMARY in edit_refused(cab, record, status=status)
    assert cab.store.card(record.id).status == "In Progress"


def test_edit_status_with_the_summary_in_the_same_edit_hands_in(cab):
    """«закрыта» in «Монитор», where there is no finish: one edit closes the card from In Progress or Review."""
    for status in ("In Progress", "Review"):
        record = card(cab, status=status)
        edit(
            cab,
            record,
            status="Done",
            final_summary="монитор закрыл P-7, нагрузка в норме",
        )
        closed = cab.store.card(record.id)
        assert closed.status == "Done" and "монитор закрыл P-7" in closed.summary


def test_a_fixed_incident_card_is_put_off_then_closed_with_its_summary(cab):
    """After kd-monitor fixed: 15 minutes off, not Review; «закрыта» closes it from In Progress and ends the defer."""
    cab.now = "2026-10-14T10:00:00Z"
    record = card(cab)
    command, session = begin(cab, record, agent="sysadmin")
    finish(
        cab,
        record,
        agent="sysadmin",
        outcome="wait_until",
        until="2026-10-14T13:15+03:00",
        note="исправлено, ждём перепроверки монитора",
    )
    end(cab, command, session)
    assert cab.store.card(record.id).status == "In Progress" and defers.active(
        cab.store, record.id
    )
    assert NO_SUMMARY in edit_refused(cab, record, status="Done")
    edit(cab, record, status="Done", final_summary="монитор перепроверил P-7: закрыта")
    assert (
        cab.store.card(record.id).status == "Done"
        and defers.active(cab.store, record.id) is None
    )


@pytest.mark.parametrize("agent", ["dev", "analyst"])
def test_other_agents_hand_in_without_a_summary(cab, agent):
    record = card(cab, assignee=f"@{agent}", project="digipaddock")
    command, session = begin(cab, record, agent=agent)
    finish(cab, record, agent=agent, outcome="review", note="ready")
    end(cab, command, session)
    assert (
        cab.store.card(record.id).status == "Review"
        and not cab.store.card(record.id).summary
    )
