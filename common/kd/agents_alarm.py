"""The rule «agents that do not work» (KD-9578) over the cabinet's ``agents.turns``: one place for root's ``kd-alert``
(the watch, its dry run) and the cabinet's ``kd-diag`` target ``agents-down`` (KD-9581).

A turn is ``{agent, at, error}`` (``kd.cabinet.agent_turns``), ``error`` empty for a clean one. An agent is down at a
moment with ERRORS error turns or more in the last WINDOW after its last clean turn there; DOWN agents down or more
start the alarm, which repeats once in REPEAT while they stay down and ends once every agent it saw down has had a
clean turn. ``replay`` runs the rule over a past span minute by minute, as the watch's timer does.
"""

import calendar
import time
from collections import Counter

WINDOW = 30 * 60
ERRORS = 2  # an agent's error turns after its last clean one
DOWN = 2  # agents down for the alarm
REPEAT = 60 * 60  # the alarm's word again while they stay down
STEP = 60  # the timer's beat


def iso(moment) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def epoch(stamp) -> float:
    return float(calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))


def down(turns, now) -> dict:
    """{agent: its errors} of the agents down at ``now``."""
    edge, stamp = iso(now - WINDOW), iso(now)
    errors = {}
    for turn in turns:
        if not edge <= turn["at"] <= stamp:
            continue
        if turn["error"]:
            errors.setdefault(turn["agent"], []).append(turn["error"])
        else:
            errors.pop(turn["agent"], None)
    return {
        agent: found for agent, found in sorted(errors.items()) if len(found) >= ERRORS
    }


def line(found) -> str:
    """«@analyst — exit 1 ×2; @dev — bwrap ×3»: each agent down with its errors, the most frequent first."""
    return "; ".join(
        f"@{agent} — "
        + ", ".join(
            error if n == 1 else f"{error} ×{n}"
            for error, n in Counter(errors).most_common()
        )
        for agent, errors in found.items()
    )


def clean(turns, now) -> set:
    """The agents whose last turn in the last WINDOW is clean."""
    edge, stamp, last = iso(now - WINDOW), iso(now), {}
    for turn in turns:
        if edge <= turn["at"] <= stamp:
            last[turn["agent"]] = not turn["error"]
    return {agent for agent, ok in last.items() if ok}


def step(state, found, clean_now, now):
    """(the alarm's state, what to say): ``down`` — it starts, ``again`` — still down REPEAT after the last word,
    ``up`` — every agent the alarm saw down has had a clean turn since; None — nothing. The state's ``agents`` are
    those still waiting for their clean turn: an agent whose errors only aged out of the window, never run again,
    keeps the alarm on — silent while fewer than DOWN are down."""
    if not state and len(found) < DOWN:
        return state, None
    if not state:
        return {"since": iso(now), "sent": iso(now), "agents": sorted(found)}, "down"
    waiting = sorted((set(state.get("agents") or ()) | set(found)) - clean_now)
    state = {**state, "agents": waiting}
    if len(found) >= DOWN and now - epoch(state["sent"]) >= REPEAT:
        return {**state, "sent": iso(now)}, "again"
    if not waiting:
        return None, "up"
    return state, None


def replay(turns, first, last) -> list:
    """[(moment, what, agents down)] of the rule over [first, last] (epochs) minute by minute from no alarm; the
    turns must reach WINDOW before ``first``."""
    state, said, now = None, [], first
    while now <= last:
        found = down(turns, now)
        state, what = step(state, found, clean(turns, now), now)
        if what is not None:
            said.append((now, what, found))
        now += STEP
    return said
