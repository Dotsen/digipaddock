"""A branch's check (KD-9573): the head of a project's target checked without a PR — asked by root's timer and
right after a merge, once per head while it runs, again in a day; a failed step paints the target red with one
Inbox card for the developer, a green newer head lifts it; a PR's red check on top of the red commit spends no
attempt and names that card."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kd import clock
from kd.cabinet import api, devchecks

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_cabinet_devchecks as dc  # noqa: E402
from test_cabinet_devchecks import BASE, MESSAGES, ask, ended, keys  # noqa: E402

env, cab = dc.env, dc.cab  # the devchecks' fixtures: KD-50 of @dev in work, its contour

M1, M2 = "1" * 40, "2" * 40
TAIL = '== pytest\nFAILED test_x\n== pytest failed (exit 1)\n== counts {"failed": 1}'


def main(cab, head=M1, user="root", **over):
    req = {
        "op": "devcheck.main",
        "project": "digipaddock",
        "repo": "acme/app",
        "head": head,
        "target": "main",
        "profiles": ["unit"],
        "contour": "app-ci",
        "timeout_s": 1200,
        "set": {},
    }
    req.update(over)
    return cab.call(user, req)


def state(cab, user="digi-forge"):
    return cab.call(user, {"op": "devcheck.main_state", "project": "digipaddock"})


def red(cab, op_id, subject="KD-70: break it (#42)"):
    ended(cab, op_id, "checks_failed", error_short=TAIL, subject=subject)


def green(cab, op_id):
    ended(cab, op_id, "passed")


def inbox(cab):
    ids = [
        r[0]
        for r in cab.store._conn.execute(
            "SELECT id FROM cards WHERE status='Inbox' AND assignee='@dev' ORDER BY rowid"
        )
    ]
    return [cab.store.card(card) for card in ids]


def later(cab, seconds):
    """Every write from now on is ``seconds`` later (the store's clock)."""
    now = datetime.strptime(cab.store._clock(), clock.ISO).replace(tzinfo=timezone.utc)
    cab.store._clock = lambda: clock.iso(now + timedelta(seconds=seconds))


def thread_keys(cab, card):
    thread = cab.store.card(card).thread
    return [
        json.loads(r[0])["key"]
        for r in cab.store._conn.execute(
            "SELECT payload FROM messages WHERE thread=? AND kind='notice' ORDER BY seq",
            (thread,),
        )
    ]


# --- the request ------------------------------------------------------------------------------------------------
def test_a_head_is_checked_once_without_a_pr_and_its_check_goes_first(cab):
    pr = ask(cab)["operation"]
    first = main(cab)
    op = first["operation"]
    assert (
        first["created"] is True and op["card"] == "" and op["requested_by"] == "root"
    )
    assert op["params"] == {
        "mode": "branch",
        "card": "",
        "project": "digipaddock",
        "repo": "acme/app",
        "pr": 0,
        "head": M1,
        "base_sha": M1,
        "target": "main",
        "profiles": ["unit"],
        "contour": "app-ci",
        "timeout_s": 1200,
        "set": {},
    }
    again = main(cab, user="digi-forge")  # the merge's own ask joins the timer's
    assert again["created"] is False and again["operation"]["id"] == op["id"]
    due = devchecks.next_due(cab.store, "app-ci", "9999-12-31T00:00:00Z")
    assert due["id"] == op["id"] and pr["id"] != op["id"]


def test_a_newer_head_supersedes_the_older_heads_check(cab):
    old = main(cab)["operation"]
    new = main(cab, M2)["operation"]
    assert new["id"] != old["id"]
    assert (
        cab.store._conn.execute(
            "SELECT state FROM operations WHERE id=?", (old["id"],)
        ).fetchone()[0]
        == "failed"
    )


def test_an_unchanged_head_is_checked_again_once_a_day(cab):
    op = main(cab)["operation"]
    green(cab, op["id"])
    later(cab, devchecks.MAIN_DAY_S - 60)
    assert main(cab)["created"] is False
    later(cab, devchecks.MAIN_DAY_S + 60)
    again = main(cab)
    assert again["created"] is True and again["operation"]["key"].endswith(":2")


def test_an_end_that_says_nothing_of_the_code_is_asked_again_soon(cab):
    op = main(cab)["operation"]
    ended(cab, op["id"], "external_unavailable", error_short="Forgejo unreachable")
    assert main(cab)["created"] is False
    later(cab, devchecks.MAIN_RETRY_S + 60)
    assert main(cab)["created"] is True


def test_only_a_projects_contour_takes_it_and_the_fields_are_exact(cab):
    with pytest.raises(api.ApiError):
        main(cab, project="elsewhere")
    with pytest.raises(api.ApiError):
        main(cab, pr=7)
    with pytest.raises(api.ApiError):
        main(cab, head="HEAD")
    with pytest.raises(api.ApiError):
        main(cab, user="digi")  # an agent never asks it


# --- the verdict ------------------------------------------------------------------------------------------------
def test_a_failed_step_paints_the_target_red_with_one_inbox_card(cab):
    op = main(cab)["operation"]
    red(cab, op["id"])
    found = state(cab)
    cards = inbox(cab)
    assert (
        len(cards) == 1
        and found["state"] == "red"
        and found["head"] == M1
        and found["card"] == cards[0].id
    )
    assert found["step"] == "pytest"
    card = cards[0]
    assert (
        card.project == "digipaddock"
        and M1[:7] in card.title
        and "pytest" in card.title
    )
    assert (
        M1 in card.description
        and "KD-70: break it (#42)" in card.description
        and "FAILED test_x" in card.description
    )
    assert f"devcheck/{op['id']}.log" in card.description


def test_a_repeat_goes_into_the_open_cards_thread_and_makes_no_second_card(cab):
    red(cab, main(cab)["operation"]["id"])
    card = state(cab)["card"]
    nxt = main(cab, M2)["operation"]
    assert (
        nxt["card"] == card and nxt["params"]["card"] == card
    )  # its status links the card
    red(cab, nxt["id"])
    assert [c.id for c in inbox(cab)] == [card] and state(cab)["head"] == M2
    assert thread_keys(cab, card) == ["notice.devcheck.main_red"]


def test_external_unavailable_does_not_paint_the_target(cab):
    op = main(cab)["operation"]
    ended(cab, op["id"], "external_unavailable", error_short="Forgejo unreachable")
    assert state(cab)["state"] == "" and inbox(cab) == []
    for cls in (
        "environment_not_ready",
        "host_lost",
        "cancelled",
        "dependency_update_required",
    ):
        later(cab, devchecks.MAIN_DAY_S * 2)
        op = main(cab)["operation"]
        ended(cab, op["id"], cls)
        assert state(cab)["state"] == "" and inbox(cab) == []


def test_a_green_newer_head_lifts_the_block_and_tells_the_card(cab):
    red(cab, main(cab)["operation"]["id"])
    card = state(cab)["card"]
    green(cab, main(cab, M2)["operation"]["id"])
    assert state(cab)["state"] == "green" and state(cab)["card"] == ""
    assert thread_keys(cab, card)[-1] == "notice.devcheck.main_green"


def test_an_older_heads_end_decides_nothing(cab):
    old = main(cab)["operation"]
    cab.store._conn.execute(
        "UPDATE operations SET state='running' WHERE id=?", (old["id"],)
    )
    main(cab, M2)
    red(cab, old["id"])  # its end came after M2 was asked
    assert state(cab)["state"] == "" and inbox(cab) == []


def test_a_closed_red_card_gets_a_new_one_on_the_next_red(cab):
    red(cab, main(cab)["operation"]["id"])
    first = state(cab)["card"]
    cab.put(first, status="Cancelled", outcome="cancelled")
    red(cab, main(cab, M2)["operation"]["id"])
    assert state(cab)["card"] != first and len(inbox(cab)) == 1


# --- the PR's attempts on a red target -----------------------------------------------------------------------------
def test_a_red_pr_check_on_top_of_the_red_target_spends_no_attempt_and_names_the_card(
    cab,
):
    red(cab, main(cab, BASE)["operation"]["id"])
    card = state(cab)["card"]
    for _ in range(devchecks.ATTEMPTS + 1):
        op = ask(cab)["operation"]
        assert op["params"]["red_main"] == BASE
        ended(cab, op["id"], "checks_failed", on_red_main=True)
    assert keys(cab)[-1] == ("notice.devcheck.checks_failed_red_main", "warn")
    thread = cab.store.card("KD-50").thread
    last = json.loads(
        cab.store._conn.execute(
            "SELECT payload FROM messages WHERE thread=? AND kind='notice' ORDER BY seq DESC LIMIT 1",
            (thread,),
        ).fetchone()[0]
    )
    assert last["params"]["reason"] == card


def test_a_red_pr_check_whose_head_lacks_the_red_commit_is_its_own(cab):
    red(cab, main(cab, BASE)["operation"]["id"])
    for _ in range(devchecks.ATTEMPTS):
        ended(cab, ask(cab)["operation"]["id"], "checks_failed", on_red_main=False)
    with pytest.raises(api.ApiError) as exc:
        ask(cab)
    assert "attempts" in str(exc.value)
    assert keys(cab)[-1] == ("notice.devcheck.checks_failed", "warn")


def test_a_pr_check_of_a_green_target_carries_no_red_commit(cab):
    green(cab, main(cab)["operation"]["id"])
    assert "red_main" not in ask(cab)["operation"]["params"]


def test_the_new_texts_are_in_both_catalogs():
    names = (
        "notice.devcheck.checks_failed_red_main",
        "notice.devcheck.main_red",
        "notice.devcheck.main_green",
        "notice.devcheck.main_retry",
        "devcheck.main.card.title",
        "devcheck.main.card.description",
    )
    for lang in ("ru", "en"):
        catalog = json.loads((MESSAGES / f"{lang}.json").read_text(encoding="utf-8"))
        assert all(catalog.get(name) for name in names), lang
