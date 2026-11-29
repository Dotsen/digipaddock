"""The platform's own alerts as incidents P-n of the server «platform» (KD-9496).

A failed unit of the agents' host, the host's Claude token, the monitor that could not wake the sysadmin and a
release without a card are incidents like a server's: ``monitor.push`` (root's kd-alert) or a release's notice
opens them under the key ``platform:<what>:<object>``. The agents' host is no server of the monitor: ``platform``
is never a row of ``servers``, so the monitor's full ``sync`` neither switches it off nor touches its incidents,
and the monitor wakes the sysadmin only for its own problems.

- A new P-n gets its card in the same write: in Inbox of ``PROJECT`` for the coordinator (``@boss``), labelled
  ``P-n`` and ``monitor:platform``, linked as the incident's primary card, with the coordinator's ``assigned``
  command.
- The same failure while the P-n is open is that P-n: its ``repeats`` and ``last_seen`` move, a higher level is
  ``incident.worse``, and the card's thread gets one silent line at most every ``REPEAT_EVERY_MIN`` minutes —
  never a new P-n or a new card.
- ``platform:monitor:*`` and ``platform:release:*`` close when their card is Done or Cancelled
  (``on_card_changed``); kd-alert's watch closes the unit's and the token's itself.
"""

from datetime import datetime, timedelta

from kd.cabinet import i18n, schema, store

SERVER = "platform"  # incidents.PLATFORM; that module loads the API, which loads this one through notices
PROJECT = "digipaddock-deploy"  # the text names the host and its journal: the deployment's project
LEAD = "boss"
LABEL = "monitor:platform"
ACTOR = "system:platform"
CLOSED_BY_CARD = ("platform:monitor:", "platform:release:")
REPEAT_KEY = "notice.platform.repeat"
REPEAT_EVERY_MIN = 60
RELEASE_KEYS = {"notice.release.degraded": ("release", "crit"), "notice.release.reinstall_uncovered": ("release", "warn")}
LEVELS = {"warn": "warn", "critical": "crit"}


def _language() -> str:
    from kd.cabinet import config

    try:
        return config.owner_language()
    except Exception:  # noqa: BLE001 — a host.json that cannot say it: the catalogs' default
        return i18n.DEFAULT


def _primary(s, n: int):
    row = s._conn.execute("SELECT card FROM incident_primary WHERE incident=?", (n,)).fetchone()
    if row is None:
        return None
    try:
        return s.card(row[0])
    except store.NotFound:
        return None


def opened(s, n: int, problem: dict, now: str) -> None:
    """The new P-n's card for the coordinator, linked and assigned, inside the opening's write."""
    from kd.cabinet import incidents

    pid = f"P-{n}"
    lang = _language()
    what = problem["check"] + (f" {problem['subject']}" if problem["subject"] not in ("", "-") else "")
    card = s.create_card({
        "title": i18n.t(lang, "platform.card.title", id=pid, what=what)[:store.TITLE_MAX],
        "project": PROJECT,
        "status": "Inbox",
        "assignee": "@" + LEAD,
        "created_by": ACTOR,
        "labels": [pid, LABEL],
        "description": i18n.t(lang, "platform.card.description", id=pid, what=what, value=problem["value"],
                              text=problem["text"], at=problem["opened_at"]),
    }, actor=ACTOR)
    s._conn.execute("INSERT OR IGNORE INTO incident_cards VALUES (?,?,?,?)", (n, card.id, ACTOR, now))
    s._conn.execute("INSERT INTO incident_primary VALUES (?,?) ON CONFLICT(incident) DO UPDATE SET card=excluded.card",
                    (n, card.id))
    s._enqueue_in_tx({
        "key": f"incident:{n}:{card.id}",
        "agent": LEAD,
        "thread": card.thread,
        "card": card.id,
        "kind": "assigned",
        "initiator": ACTOR,
        "text": f"[platform] {card.id}: the platform's incident {pid} ({what}) is yours to route. Read the linked "
                "incident and its card, decide who works it and hand the card over; the incident closes by itself.",
    })
    incidents._event(s, ACTOR, "assigned", n, card=card.id, server=SERVER, at=now)


def repeated(s, found, problem: dict, now: str) -> None:
    """The same failure while its P-n is open: the P-n moves on, its card hears of it at most once an hour."""
    from kd.cabinet import incidents

    n = found["n"]
    at = max(found["last_seen"], problem["opened_at"])
    fields = {"last_seen": at, "repeats": found["repeats"] + 1, "updated": now, "value": problem["value"],
              "text": problem["text"]}
    worse = incidents.LEVELS[problem["level"]] > incidents.LEVELS.get(found["level"], 0)
    if worse:
        fields.update(level=problem["level"], max_level=incidents._worse(found["max_level"], problem["level"]))
    incidents._update(s, n, **fields)
    if worse:
        incidents._event(s, incidents.MONITOR_ACTOR, "worse", n, level=problem["level"], value=problem["value"],
                         at=problem["opened_at"])
    card = _primary(s, n)
    if card is None or card.terminal:
        return
    last = s._conn.execute(
        "SELECT MAX(created) FROM messages WHERE thread=? AND kind='notice' AND json_extract(payload, '$.key')=?"
        " AND json_extract(payload, '$.params.id')=?", (card.thread, REPEAT_KEY, f"P-{n}")).fetchone()[0]
    if last and last > _ago(now, REPEAT_EVERY_MIN):
        return
    # a line of the thread, no notice event: the feed shows it, nobody is pushed or woken
    s.add_thread_message(card.thread, author=ACTOR, kind="notice", body="", payload={
        "key": REPEAT_KEY, "level": "info", "source": "alert",
        "params": {"id": f"P-{n}", "count": fields["repeats"], "value": problem["value"][:200]}})


def from_notice(s, *, key: str, level: str, params: dict, now: str):
    """A release's warn or critical notice without a card (``notices``) as its platform incident; None — not
    one of them."""
    if key not in RELEASE_KEYS or level not in LEVELS:
        return None
    from kd.cabinet import incidents

    check, _ = RELEASE_KEYS[key]
    rev = str(params.get("rev") or "?")[:64]
    text = i18n.render(_language(), {"key": key, "params": params}) or key
    with s.transaction():
        return incidents._open(s, {"problem": {
            "key": f"platform:release:{rev}", "server": SERVER, "check": check, "subject": rev,
            "level": LEVELS[level], "value": text[:incidents.VALUE_MAX], "text": text, "opened_at": now}}, now)


def on_card_changed(ctx, event) -> None:
    """A card closed (Done or Cancelled): the platform incidents it leads that close with their card close."""
    after = ((event.get("payload") or {}).get("after") or {}).get("status")
    if after not in schema.TERMINAL:
        return
    from kd.cabinet import incidents

    s, now = ctx.store, ctx.now()
    rows = s._conn.execute(
        "SELECT i.* FROM incidents i JOIN incident_primary p ON p.incident=i.n WHERE p.card=? AND i.server=?"
        " AND i.status!='resolved'", (event["card"], SERVER)).fetchall()
    for row in rows:
        if row["key"].startswith(CLOSED_BY_CARD):
            incidents._resolve(s, {"problem_key": row["key"], "opened_at": row["opened_at"], "at": now,
                                   "how": "close"}, now)


def _ago(now: str, minutes: int) -> str:
    moment = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ") - timedelta(minutes=minutes)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
