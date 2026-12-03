"""The owner's own Inbox cards nothing moved for days (KD-9577): the inbox's block with each card's actions.

The block and ``kd-board watch``'s daily reminder read one rule, ``owner_inbox_stale`` of ``watch.json``
(``attention_rules.owner_inbox_stale``): the reminder leads here, and a card leaves the block once it moves — taken
to To Do on its project's agent, given to the analyst for a brief, put off, or cancelled.
"""

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from kd import attention_rules
from kd.cabinet import api, users

WATCH = Path(__file__).resolve().parents[3] / "common" / "coordination" / "watch.json"
# the card's own actions the block offers; put off and cancel are the card's routes
ACTIONS = ("start", "brief")


def held(record) -> bool:
    """An owner's own Inbox card: the rule's subject, whose last edit ``card.list`` names."""
    return record.status == "Inbox" and record.assignee == api.OWNER


def edited_map(store, card_ids: Iterable[str]) -> Dict[str, str]:
    """{card: its last edit that was more than a comment} — a comment is a message, and messages do not move it."""
    ids = sorted(set(card_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {
        row[0]: row[1]
        for row in store._conn.execute(
            f"SELECT card, MAX(ts) FROM events WHERE kind='card.changed' AND card IN ({marks}) "
            "AND json_extract(payload, '$.fields') != json_array('comment') GROUP BY card",
            ids,
        ).fetchall()
    }


def config(ctx) -> Optional[attention_rules.Config]:
    """The deployed rule set (``ctx.watch_config`` in tests), or None when it is unreadable: the block stays empty."""
    try:
        with open(
            getattr(ctx, "watch_config", None) or WATCH, encoding="utf-8"
        ) as handle:
            return attention_rules.load_config(json.load(handle))
    except (OSError, ValueError):
        return None


def stale(ctx, principal, *, actions: bool = True) -> List[dict]:
    """The block's cards for this person — those they may move — each with ``actions``: the card's start (to its
    project's agent; absent when the route is the owner himself) and brief, as the card page offers them. The
    badge's count asks without them (``actions=False``): it reads only the owner's Inbox cards, no card's actions."""
    # at call time: the watch's journal module reaches the cabinet's API, and flow imports the API
    from kd import watch
    from kd.cabinet import flow

    rules = config(ctx)
    if rules is None:
        return []
    try:
        records = api.dispatch(
            ctx,
            principal,
            {"op": "card.list", "status": "Inbox", "assignee": api.OWNER},
        )["cards"]
    except api.ApiError:
        return []
    picked = set(
        attention_rules.owner_inbox_stale(
            rules, watch.card_snapshot(records), users.parse_time(ctx.now())
        )
    )
    out = []
    for record in records:
        if record["id"] not in picked or not api.allowed(
            ctx, principal, "cards.transition", record["project"]
        ):
            continue
        if not actions:
            out.append(record)
            continue
        offered = flow.actions(ctx, principal, ctx.store.card(record["id"]))
        out.append(
            {
                **record,
                "actions": [
                    a
                    for a in offered
                    if a["id"] in ACTIONS and a.get("reason") != flow.NO_AGENT
                ],
            }
        )
    return out


def days(ctx) -> int:
    """The rule's threshold the block names (0 when the rules are unreadable)."""
    rules = config(ctx)
    return (
        rules.rules[attention_rules.OWNER_INBOX]["afterDays"]
        if rules is not None
        else 0
    )
