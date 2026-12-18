"""kd-alert: a failed unit is an incident P-n of the platform in the cabinet; Telegram only when the cabinet did not
take it — otherwise the watch's copy of the new critical incident (KD-9496)."""

import io
import os
import re
import subprocess
from pathlib import Path

import pytest

COMMON = Path(__file__).resolve().parent.parent
NOW = 1_000_000.0
ALERTS = "https://cabinet.example/incidents"  # where the cabinet lists the platform's alerts

JOURNAL = (
    "Started DigiPaddock\n"
    "kd-board watch: доска не прочитана — тик пропущен\n"
    "что-то постороннее\n"
    "kd-board watch: конфигурация не прочитана (OSError)\n"
    "хвост без причины\n"
)


class Sender:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


class Desk:
    """The cabinet as kd-alert reaches it: ``monitor.push`` of one item (``open``) and ``notice.post`` (``post``);
    ``ok`` False — it does not take them."""

    def __init__(self, ok=True):
        self.opened, self.posted, self.ok = [], [], ok

    def open(self, item):
        self.opened.append(item)
        return {"key": item["key"], "incident": 7, "new": True} if self.ok else None

    def post(self, source, level, key, params):
        self.posted.append((source, level, key, params))
        return self.ok

    @property
    def problems(self):
        return [item["problem"] for item in self.opened]


def run(kd_alert, tmp_path, argv=("digipaddock-board-watch",), journal=lambda unit, inv=None: JOURNAL, env=None, now=NOW,
        sender=None, desk=None, pult=True, link=lambda: ALERTS, retry=lambda unit, now: False):
    err = io.StringIO()
    sender = sender if sender is not None else Sender()
    desk = desk if desk is not None else Desk()
    pult_env = tmp_path / "pult.env"
    if pult:
        pult_env.write_text("x=1")
    code = kd_alert.main(
        list(argv), journal=journal, clock=lambda: now, stamp_dir=tmp_path / "run", sender=sender, poster=desk.post,
        opener=desk.open, link=link, hostname="stage", env=env or {}, pult_env=pult_env, stderr=err, retry=retry)
    return code, desk, sender, err.getvalue()


def test_service_failure_opens_a_critical_platform_incident_and_leaves_telegram_to_the_watch(kd_alert, tmp_path):
    code, desk, sender, _ = run(kd_alert, tmp_path)
    assert code == 0
    (item,) = desk.opened
    assert item["kind"] == "open" and item["key"].startswith("alert:")
    unit, reason = "digipaddock-board-watch.service", "kd-board watch: конфигурация не прочитана (OSError)"
    assert item["problem"] == {
        "key": f"platform:unit:{unit}", "server": "platform", "check": "unit", "subject": unit, "level": "crit",
        "value": reason, "text": f"⚠️ stage · сбой {unit}: {reason}", "opened_at": "1970-01-12T13:46:40Z"}
    assert desk.posted == [] and sender.sent == []  # one failure, one message: the watch's, with the P-n's page
    assert not (tmp_path / "run" / "alert-digipaddock-board-watch").exists()


def test_the_incident_item_is_what_the_cabinet_takes(kd_alert, tmp_path):
    from kd.cabinet import api, incidents  # noqa: F401 — the API first: it loads the incidents' registry

    _, desk, _, _ = run(kd_alert, tmp_path, journal=lambda unit, inv=None: "kd-cabinet: " + "ж" * 3000 + "\n",
                        argv=("digipaddock-cabinet",))
    (item,) = desk.opened
    problem = incidents._problem(item["problem"])
    assert len(problem["value"]) == incidents.VALUE_MAX and problem["server"] == "platform"
    assert len(item["key"]) <= 128


def test_a_repeat_goes_to_the_cabinet_which_dedups_it(kd_alert, tmp_path):
    """No stamp silences the cabinet: the same P-n takes a repeat as a line of its card."""
    run(kd_alert, tmp_path)
    _, desk, _, _ = run(kd_alert, tmp_path, now=NOW + 60)
    assert [p["key"] for p in desk.problems] == ["platform:unit:digipaddock-board-watch.service"]


def test_duplicate_is_plain_text_with_the_alerts_link_when_the_cabinet_is_down(kd_alert, tmp_path):
    _, _, sender, _ = run(kd_alert, tmp_path, journal=lambda unit, inv=None: "kd-cabinet: <b>boom</b> & x\n",
                          argv=("digipaddock-cabinet",), desk=Desk(ok=False))
    (text,) = sender.sent
    assert text == "⚠️ stage · сбой digipaddock-cabinet.service: kd-cabinet: <b>boom</b> & x\n" + ALERTS
    assert "&lt;" not in text and "&amp;" not in text


def test_duplicate_goes_when_the_cabinet_is_down(kd_alert, tmp_path):
    code, _, sender, err = run(kd_alert, tmp_path, desk=Desk(ok=False))
    assert code == 0 and len(sender.sent) == 1
    assert "kd-board watch: конфигурация не прочитана" in err  # the journal keeps what the cabinet missed
    assert (tmp_path / "run" / "alert-digipaddock-board-watch").exists()


def test_both_down_still_logs_and_exits_zero(kd_alert, tmp_path):
    code, _, _, err = run(kd_alert, tmp_path, desk=Desk(ok=False), sender=Sender(ok=False))
    assert code == 0 and "сбой digipaddock-board-watch.service" in err
    assert not (tmp_path / "run" / "alert-digipaddock-board-watch").exists()  # nothing delivered: the next failure speaks


def test_no_pult_env_no_duplicate(kd_alert, tmp_path):
    code, desk, sender, _ = run(kd_alert, tmp_path, pult=False, desk=Desk(ok=False))
    assert code == 0 and len(desk.opened) == 1 and sender.sent == []


def test_no_cabinet_origin_no_link(kd_alert, tmp_path):
    _, _, sender, _ = run(kd_alert, tmp_path, link=lambda: "", desk=Desk(ok=False))
    assert not sender.sent[0].endswith("/incidents") and "\n" not in sender.sent[0]


def test_the_link_of_a_duplicate_is_the_incidents_of_the_cabinet(kd_alert, monkeypatch):
    """A copy the cabinet did not number leads to the incidents page, where its P-n appears."""
    monkeypatch.setattr(kd_alert, "cabinet_origin", lambda: "https://cabinet.example")
    assert kd_alert.alerts_link() == ALERTS
    monkeypatch.setattr(kd_alert, "cabinet_origin", lambda: "")
    assert kd_alert.alerts_link() == ""


def test_unit_name_comes_from_monitor_unit(kd_alert, tmp_path):
    units = []
    _, desk, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-board-sync",), env={"MONITOR_UNIT": "digipaddock-board-sync.service"},
                        journal=lambda unit, inv=None: units.append(unit) or JOURNAL)
    assert units == ["digipaddock-board-sync.service"] and desk.problems[0]["subject"] == "digipaddock-board-sync.service"


@pytest.mark.parametrize("name, unit", [("digipaddock-board-sync", "digipaddock-board-sync.service"),
                                        ("digipaddock-release", "digipaddock-release.service"),
                                        ("digipaddock-monitor", "digipaddock-monitor.service"),
                                        ("hindsight-api", "hindsight-api.service")])
def test_without_monitor_unit_the_name_names_the_unit(kd_alert, tmp_path, name, unit):
    units = []
    run(kd_alert, tmp_path, argv=(name,), env={"MONITOR_UNIT": "bad unit; rm"},
        journal=lambda u, inv=None: units.append(u) or "")
    assert units == [unit]


def test_reason_is_the_last_kd_line_of_the_invocation(kd_alert):
    assert kd_alert.reason_from(JOURNAL, "digipaddock-board-watch") == "kd-board watch: конфигурация не прочитана (OSError)"
    assert kd_alert.reason_from("a\nstart-agent: сервер не отвечает 30 с\n", "x") == "причина не найдена в журнале"
    assert kd_alert.reason_from("sysadmin: started\nsysadmin: running\n", "sysadmin") == "sysadmin: started"
    assert kd_alert.reason_from("ничего\n", "x") == "причина не найдена в журнале"
    traceback = "Traceback (most recent call last):\n  File x\nValueError: bad state\n"
    assert kd_alert.reason_from(traceback, "digipaddock-cabinet", own=True) == "ValueError: bad state"


def test_invocation_id_is_used_for_journal_and_result_is_shown(kd_alert, tmp_path):
    calls = []
    inv = "a" * 32
    _, desk, _, _ = run(kd_alert, tmp_path, journal=lambda unit, i=None: calls.append(i) or "kd-release: сбой: баг\n",
                        argv=("digipaddock-release",),
                        env={"MONITOR_INVOCATION_ID": inv, "MONITOR_SERVICE_RESULT": "exit-code", "MONITOR_EXIT_STATUS": "1"})
    assert calls == [inv]
    assert desk.problems[0]["value"] == "kd-release: сбой: баг (результат: exit-code, код 1)"
    assert desk.opened[0]["key"].startswith(f"alert:{inv}:")


@pytest.mark.parametrize("bad", ["", "xyz", "A" * 32, "a" * 31, "a" * 32 + "\n--x", "../" + "a" * 29])
def test_invalid_invocation_id_falls_back_to_unit_journal(kd_alert, tmp_path, bad):
    calls = []
    run(kd_alert, tmp_path, journal=lambda unit, i=None: calls.append(i) or JOURNAL, env={"MONITOR_INVOCATION_ID": bad})
    assert calls == [None]


def test_no_reason_mentions_result(kd_alert, tmp_path):
    _, desk, _, _ = run(kd_alert, tmp_path, journal=lambda unit, i=None: "", env={"MONITOR_SERVICE_RESULT": "timeout"})
    assert desk.problems[0]["value"] == "причина не найдена в журнале (результат: timeout)"


def test_journal_failure_still_alerts(kd_alert, tmp_path):
    def broken(unit, inv=None):
        raise OSError("нет journalctl")

    code, desk, _, _ = run(kd_alert, tmp_path, journal=broken)
    assert code == 0 and "причина не найдена в журнале" in desk.problems[0]["value"]


def test_a_fresh_stamp_silences_only_the_telegram_copy_of_a_cabinet_that_is_down(kd_alert, tmp_path):
    stamp = tmp_path / "run" / "alert-digipaddock-board-watch"
    stamp.parent.mkdir()
    stamp.write_text("")
    os.utime(stamp, (NOW - 59 * 60, NOW - 59 * 60))
    _, desk, sender, _ = run(kd_alert, tmp_path, desk=Desk(ok=False))
    assert len(desk.opened) == 1 and sender.sent == []
    _, _, sender, _ = run(kd_alert, tmp_path, now=NOW + 61 * 60, desk=Desk(ok=False))
    assert len(sender.sent) == 1 and stamp.stat().st_mtime == NOW + 61 * 60


def test_stamps_are_per_name(kd_alert, tmp_path):
    run(kd_alert, tmp_path, desk=Desk(ok=False))
    _, _, sender, _ = run(kd_alert, tmp_path, argv=("digipaddock-release",), desk=Desk(ok=False))
    assert len(sender.sent) == 1


@pytest.mark.parametrize("argv", [(), ("Bad Name",), ("../x",), ("a" * 33,), ("a", "b")])
def test_invalid_name_exits_2(kd_alert, tmp_path, argv):
    code, desk, sender, _ = run(kd_alert, tmp_path, argv=argv)
    assert code == 2 and desk.opened == desk.posted == [] and sender.sent == []


# --- the monitor's fallback (kd-alert kd-monitor) ---

MON_JOURNAL = (
    "Started kd-monitor\n"
    "kd-monitor: node-a · сертификаты: 10, ближайший example.org — 37 дн\n"
    "посторонняя строка\n"
    "kd-monitor: node-a · диск /: 96%\n"
)


def fresh_stamp(tmp_path, name="digipaddock-monitor"):
    stamp = tmp_path / "run" / f"alert-{name}"
    stamp.parent.mkdir(exist_ok=True)
    stamp.write_text("")
    os.utime(stamp, (NOW - 60, NOW - 60))
    return stamp


def test_monitor_fallback_opens_its_incident_and_posts_accepted_as_info(kd_alert, tmp_path):
    stamp = fresh_stamp(tmp_path)
    j = MON_JOURNAL + "kd-monitor: принято: P-7: x\nkd-monitor: история снимков node-b: [Errno 13]\n"
    code, desk, sender, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",), journal=lambda unit, inv=None: j,
                                env={"MONITOR_SERVICE_RESULT": "exit-code", "MONITOR_EXIT_STATUS": "3"})
    assert code == 0
    (problem,) = desk.problems
    lines = "node-a · сертификаты: 10, ближайший example.org — 37 дн\nnode-a · диск /: 96%"
    assert (problem["key"], problem["check"], problem["subject"], problem["level"]) == (
        "platform:monitor:fallback", "monitor", "fallback", "crit")
    assert problem["value"] == "node-a · сертификаты: 10, ближайший example.org — 37 дн"
    assert problem["text"] == "🔴 stage · монитор: сисадмин недоступен, критичное без разбора\n" + lines
    assert desk.posted == [
        ("monitor", "info", "notice.alert.accepted", {"host": "stage", "lines": "P-7: x"}),
        ("monitor", "info", "notice.alert.service", {"host": "stage", "lines": "история снимков node-b: [Errno 13]"}),
    ]
    assert sender.sent == []
    assert stamp.stat().st_mtime == NOW - 60  # the stamp only from a real failure


def test_monitor_fallback_goes_to_telegram_when_the_cabinet_is_down_stamp_or_not(kd_alert, tmp_path):
    fresh_stamp(tmp_path)
    _, _, sender, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",), journal=lambda unit, inv=None: MON_JOURNAL,
                          desk=Desk(ok=False))
    assert len(sender.sent) == 1 and sender.sent[0].startswith("🔴 stage · монитор: сисадмин недоступен")


def test_monitor_accepted_only_is_info_without_duplicate(kd_alert, tmp_path):
    _, desk, sender, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",),
                             journal=lambda unit, inv=None: "kd-monitor: принято: P-7: x\n")
    assert [p[1] for p in desk.posted] == ["info"] and desk.opened == [] and sender.sent == []
    assert not (tmp_path / "run" / "alert-digipaddock-monitor").exists()


def test_monitor_error_is_a_unit_failure(kd_alert, tmp_path):
    j = "kd-monitor: node-a · диск /: 96%\nkd-monitor: ошибка: state.json недоступен\n"
    _, desk, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",), journal=lambda unit, inv=None: j,
                        env={"MONITOR_SERVICE_RESULT": "exit-code"})
    (problem,) = desk.problems
    assert (problem["key"], problem["value"]) == ("platform:unit:digipaddock-monitor.service",
                                                  "ошибка: state.json недоступен")
    assert problem["text"].endswith("ошибка: state.json недоступен\nnode-a · диск /: 96% (результат: exit-code)")


def test_monitor_lines_are_capped(kd_alert, tmp_path):
    j = "".join(f"kd-monitor: s{i} · диск /: 9%\n" for i in range(15))
    _, desk, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",), journal=lambda unit, inv=None: j)
    assert len(desk.problems[0]["text"].splitlines()) == 1 + kd_alert.MONITOR_MAX_LINES


def test_cyrillic_reason_and_lines_fit_the_cabinet(kd_alert, tmp_path):
    # Final review: 2000 characters of «—» (3 bytes each) are 6 KB in UTF-8; the cut is by the bytes the cabinet
    # counts, not by characters — and an incident's value and text are within the cabinet's limits.
    from kd.cabinet import api, incidents, notices  # noqa: F401 — the API first: it loads the incidents' registry
    _, unit, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-cabinet",),
                        journal=lambda unit, inv=None: "kd-cabinet: " + "—\"ж" * 1000 + "\n")
    j = "".join(f"kd-monitor: s{i} · " + "—" * 400 + "\n" for i in range(11)) + "kd-monitor: принято: " + "—" * 3000
    _, monitor, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-monitor",), journal=lambda unit, inv=None: j)
    for _, _, _, params in monitor.posted:
        assert notices._params(params) == params
    for problem in unit.problems + monitor.problems:
        assert incidents._problem(problem)["text"] == problem["text"]
    assert unit.problems[0]["value"].startswith("kd-cabinet: —\"ж—")
    assert monitor.problems[0]["value"].startswith("s0 · ——")


def test_the_cabinet_is_asked_first_and_telegram_only_after_it_refused(kd_alert, tmp_path):
    order = []
    desk, sender = Desk(ok=False), Sender()
    run(kd_alert, tmp_path, sender=lambda text: order.append("telegram") or sender(text),
        desk=type("D", (), {"open": lambda self, item: order.append("cabinet") or desk.open(item),
                            "post": desk.post})())
    assert order == ["cabinet", "telegram"]


@pytest.mark.parametrize("make", ["cabinet_poster", "cabinet_opener"])
def test_the_cabinet_waits_at_most_ten_seconds(kd_alert, monkeypatch, make):
    from kd.cabinet import client as cabinet_client
    made = []

    class Client:
        def __init__(self, timeout=None, **kw):
            made.append(timeout)

        def call(self, request):
            return {"ok": True, "results": [{"key": "k", "incident": 1, "new": True}]}

    monkeypatch.setattr(cabinet_client, "Client", Client)
    if make == "cabinet_poster":
        assert kd_alert.cabinet_poster()("alert", "critical", "notice.alert.unit",
                                         {"host": "h", "unit": "u", "reason": "r"}) is True
    else:
        assert kd_alert.cabinet_opener()({"key": "k"})["incident"] == 1
    assert made and all(t is not None and t <= 10 for t in made)


def test_an_opener_answers_none_for_a_refused_item_or_an_absent_cabinet(kd_alert, monkeypatch, capsys):
    from kd.cabinet import client as cabinet_client

    class Refused:
        def __init__(self, timeout=None, **kw):
            pass

        def call(self, request):
            return {"results": [{"key": "k", "error": "level is one of ok, warn, crit"}]}

    class Down(Refused):
        def call(self, request):
            raise cabinet_client.CabinetError("unavailable", "no socket")

    for client in (Refused, Down):
        monkeypatch.setattr(cabinet_client, "Client", client)
        assert kd_alert.cabinet_opener()({"key": "k"}) is None
    assert capsys.readouterr().err.count("the incident is not opened") == 2


# --- files ---

def test_script_is_lf_python3():
    data = (COMMON / "bin/kd-alert").read_bytes()
    assert data.startswith(b"#!/usr/bin/env python3\n") and b"\r\n" not in data


def test_script_is_executable_in_git_index():
    out = subprocess.run(["git", "ls-files", "-s", "common/bin/kd-alert"], cwd=COMMON.parent,
                         capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        pytest.skip("not in the git index yet")
    assert out.stdout.startswith("100755")


def test_alert_unit_runs_as_root_oneshot():
    unit = (COMMON / "systemd/digipaddock-alert@.service").read_text(encoding="utf-8")
    assert "Type=oneshot" in unit and "ExecStart=/usr/local/bin/kd-alert %i\n" in unit
    assert "TimeoutStartSec=60" in unit
    assert "User=" not in unit


@pytest.mark.parametrize("unit", ["digipaddock-cabinet.service", "digipaddock-cabinet-push.service", "digipaddock-session-host.service",
                                  "digipaddock-board-sync.service", "digipaddock-board-watch.service", "digipaddock-release.service"])
def test_unattended_units_alert_on_failure(unit):
    text = (COMMON / "systemd" / unit).read_text(encoding="utf-8")
    stem = unit.removesuffix(".service")
    assert f"OnFailure=digipaddock-alert@{stem}.service\n" in text.split("[Service]", 1)[0]


def test_stage_setup_installs_alert_unit_and_link():
    text = (COMMON / "install/stage_setup.sh").read_text(encoding="utf-8")
    assert 'ln -sfn "$REPO/common/bin/kd-alert" "$ALERT_LINK"' in text
    loop = re.search(r'^UNITS="(.*)"$', (COMMON / "install/render_host.sh").read_text(encoding="utf-8"), re.M).group(1).split()
    assert "digipaddock-alert@.service" in loop


def test_pult_env_path_is_the_products(kd_alert):
    assert kd_alert.PULT_ENV == "/etc/digipaddock/pult.env" and kd_alert.COMMON == "/opt/digipaddock/common"


# --- kd-alert --watch: what the cabinet cannot duplicate to Telegram itself -------------------------

BASE = "https://cabinet.example"


class Cabinet:
    """The cabinet's socket as root sees it: its state, its journal; ``down`` — it does not answer."""

    def __init__(self, events=(), cursor=None, down=False, incidents=(), turns=()):
        self.events, self.state, self.down, self.calls, self.notices = list(events), {}, down, [], []
        self.incidents, self.pushed, self.turns = list(incidents), [], list(turns)
        if cursor is not None:
            self.state["alert-watch"] = cursor

    def __call__(self, request):
        self.calls.append(request)
        if self.down:
            raise Unavailable()
        op = request["op"]
        if op == "notice.post":
            self.notices.append(request)
            return {}
        if op == "incident.list":
            return {"items": [i for i in self.incidents if i["server"] == request.get("server", i["server"])]}
        if op == "monitor.push":
            self.pushed.extend(request["items"])
            return {"results": [{"key": item["key"], "incident": 9, "new": True} for item in request["items"]]}
        if op == "agents.turns":
            return {"turns": [t for t in self.turns if request["since"] <= t["at"] < request["until"]]}
        if op == "state.get":
            return {"value": self.state.get(request["key"])}
        if op == "state.set":
            self.state[request["key"]] = request["value"]
            return {}
        if "before" in request:
            return {"events": sorted(self.events, key=lambda e: -e["seq"])[:request["limit"]]}
        found = [e for e in self.events if e["seq"] > request["after"]][:request["limit"]]
        return {"events": found, "last": found[-1]["seq"] if found else request["after"]}


class Unavailable(Exception):
    kind = "unavailable"


def failed(seq, agent="dev", card="KD-5", error="exit 1", was="working"):
    return {"seq": seq, "kind": "session.changed", "card": card,
            "payload": {"session": "s1", "agent": agent, "state": "failed", "was": was, "error": error}}


def denied(seq, card="KD-7"):
    return {"seq": seq, "kind": "notice", "card": card, "payload": {
        "source": "exec", "level": "warn", "key": "notice.exec.denied",
        "params": {"agent": "@sysadmin", "server": "node-x", "rule": "rm-root", "command": "rm -rf /"}}}


def watch(kd_alert, tmp_path, cabinet, now=NOW, sender=None, pult=True, socket_up=True, token_age=None,
          failed=lambda unit: False):
    err = io.StringIO()
    sender = sender if sender is not None else Sender()
    pult_env = tmp_path / "pult.env"
    if pult:
        pult_env.write_text("x=1")
    code = kd_alert.watch(call=cabinet, socket_up=lambda: socket_up, clock=lambda: now, stamp_dir=tmp_path / "run",
                          sender=sender, base=BASE, hostname="stage", pult_env=pult_env, stderr=err,
                          token_age=lambda: token_age, failed=failed)
    return code, sender, err.getvalue()


def platform_row(n, key, level="crit", status="open", muted_until="", last_seen="1970-01-12T13:00:00Z"):
    _, check, subject = key.split(":", 2)
    return {"n": n, "id": f"P-{n}", "key": key, "server": "platform", "check": check, "subject": subject,
            "level": level, "status": status, "muted_until": muted_until, "opened_at": "1970-01-12T12:00:00Z",
            "last_seen": last_seen}


@pytest.mark.parametrize("age", [None, 100.0, 334.9])
def test_watch_says_nothing_of_a_young_or_absent_claude_token(kd_alert, tmp_path, age):
    cabinet = Cabinet(cursor=4)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, token_age=age)
    assert cabinet.pushed == [] and cabinet.notices == [] and sender.sent == []


def test_watch_opens_a_warn_incident_a_month_before_the_claude_token_expires_once(kd_alert, tmp_path):
    """the token lives a year from its put — the warn P-n from day 335; an open one is not pushed again."""
    cabinet = Cabinet(cursor=4)
    watch(kd_alert, tmp_path, cabinet, token_age=340.2)
    (item,) = cabinet.pushed
    problem = item["problem"]
    assert (item["kind"], problem["key"], problem["server"], problem["level"]) == (
        "open", "platform:token:claude", "platform", "warn")
    assert "25 дн." in problem["text"] and "put claude-token" in problem["text"] and cabinet.notices == []
    cabinet.incidents = [platform_row(5, "platform:token:claude", level="warn")]
    watch(kd_alert, tmp_path, cabinet, now=NOW + 3600, token_age=340.3)
    assert len(cabinet.pushed) == 1


def test_watch_raises_the_claude_token_to_critical_in_its_last_week(kd_alert, tmp_path):
    cabinet = Cabinet(cursor=4, incidents=[platform_row(5, "platform:token:claude", level="warn")])
    watch(kd_alert, tmp_path, cabinet, token_age=360.0)
    (item,) = cabinet.pushed
    assert item["problem"]["level"] == "crit" and "5 дн." in item["problem"]["text"]
    cabinet.incidents = [platform_row(5, "platform:token:claude", level="crit")]
    watch(kd_alert, tmp_path, cabinet, now=NOW + 60, token_age=371.0)
    assert len(cabinet.pushed) == 1  # crit already: expired is the same P-n


def test_watch_says_the_claude_token_expired_after_its_year(kd_alert, tmp_path):
    """Past the year it is not «expires in 0 days» — the agents cannot sign in."""
    cabinet = Cabinet(cursor=4)
    watch(kd_alert, tmp_path, cabinet, token_age=370.0)
    (item,) = cabinet.pushed
    text = item["problem"]["text"]
    assert item["problem"]["level"] == "crit" and "истёк" in text and "0 дн." not in text


def test_a_new_claude_token_closes_its_incident(kd_alert, tmp_path):
    cabinet = Cabinet(cursor=4, incidents=[platform_row(5, "platform:token:claude")])
    watch(kd_alert, tmp_path, cabinet, token_age=0.1)
    assert cabinet.pushed == [{"key": "alert-watch:resolve:P-5", "kind": "resolve", "problem_key": "platform:token:claude",
                               "opened_at": "1970-01-12T12:00:00Z", "at": "1970-01-12T13:46:40Z"}]
    cabinet.pushed = []
    watch(kd_alert, tmp_path, cabinet, token_age=None)  # no token on this host: nothing is closed blind
    assert cabinet.pushed == []


def test_watch_closes_a_unit_incident_once_the_unit_runs_and_stays_up(kd_alert, tmp_path):
    unit = "digipaddock-board-sync.service"
    quiet = kd_alert.iso(NOW - kd_alert.UNIT_QUIET)
    calm = platform_row(5, f"platform:unit:{unit}", last_seen=quiet)
    flapping = platform_row(6, "platform:unit:digipaddock-release.service", last_seen=kd_alert.iso(NOW - 60))
    down = platform_row(7, "platform:unit:digipaddock-cabinet.service", last_seen=quiet)
    gone = platform_row(8, f"platform:unit:{unit}", status="resolved", last_seen=quiet)
    cabinet = Cabinet(cursor=4, incidents=[calm, flapping, down, gone])
    asked = []
    watch(kd_alert, tmp_path, cabinet, failed=lambda u: asked.append(u) or u == "digipaddock-cabinet.service")
    assert [i["problem_key"] for i in cabinet.pushed] == [f"platform:unit:{unit}"]
    assert set(asked) == {unit, "digipaddock-cabinet.service"}  # the flapping one is not even asked


def test_a_name_that_is_no_unit_is_never_closed(kd_alert):
    assert kd_alert.unit_failed("x; rm -rf /") is True


def test_watch_duplicates_a_new_critical_platform_incident_once_with_its_page(kd_alert, tmp_path):
    opened = incident(5, server="platform", check="unit", subject="digipaddock-board-sync.service",
                      key="platform:unit:digipaddock-board-sync.service", value="kd-board: сбой")
    cabinet = Cabinet([opened], cursor=4)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    (text,) = sender.sent
    assert text == ("⚠️ stage\n"
                    f"🔴 P-3 · Платформа · unit digipaddock-board-sync.service: kd-board: сбой — {BASE}/incidents/P-3")
    _, again, _ = watch(kd_alert, tmp_path, cabinet)
    assert again.sent == []  # the repeat is no new event: one failure, one message


@pytest.mark.parametrize("row", [platform_row(3, "platform:token:claude", status="acknowledged"),
                                 platform_row(3, "platform:token:claude", muted_until="1970-01-12T14:46:40Z")])
def test_a_quiet_platform_incident_is_no_telegram_even_when_it_gets_worse(kd_alert, tmp_path, row):
    cabinet = Cabinet([incident(5, kind="worse")], cursor=4, incidents=[row])
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert sender.sent == []


def test_after_the_mute_a_platform_incident_is_telegram_again(kd_alert, tmp_path):
    row = platform_row(3, "platform:token:claude", muted_until="1970-01-12T13:46:00Z")
    cabinet = Cabinet([incident(5, kind="worse")], cursor=4, incidents=[row])
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert len(sender.sent) == 1


def test_another_servers_mute_does_not_silence_its_telegram(kd_alert, tmp_path):
    """Only the platform's mute is the watch's to honour (the monitor's own servers keep theirs)."""
    cabinet = Cabinet([incident(5)], cursor=4)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert len(sender.sent) == 1
    assert [c["server"] for c in cabinet.calls if c["op"] == "incident.list"] == ["platform"]


def test_watch_starts_at_the_journal_end_and_sends_nothing_old(kd_alert, tmp_path):
    cabinet = Cabinet([failed(3), denied(4)])
    code, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert code == 0 and sender.sent == []
    assert cabinet.state["alert-watch"] == 4


def test_watch_duplicates_a_failed_session_and_a_denylist_refusal_in_one_message(kd_alert, tmp_path):
    cabinet = Cabinet([failed(5), failed(6, agent="analyst", card=""), denied(7), denied(8, card="")], cursor=4)
    code, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert code == 0
    (text,) = sender.sent
    assert text == (
        "⚠️ stage\n"
        f"Сессия @dev завершилась сбоем: exit 1 — {BASE}/cards/KD-5\n"
        f"Сессия @analyst завершилась сбоем: exit 1 — {BASE}/agents/analyst\n"
        f"⛔ @sysadmin · node-x · отказ: правило rm-root: rm -rf / — {BASE}/cards/KD-7\n"
        f"⛔ @sysadmin · node-x · отказ: правило rm-root: rm -rf / — {BASE}/feed")  # no card: a line of the feed
    assert cabinet.state["alert-watch"] == 8


def test_watch_says_what_to_do_about_an_auth_failed_session(kd_alert, tmp_path):
    """Claude refused the credentials — the duplicate names the remedy, not «auth_failed»."""
    cabinet = Cabinet([failed(5, agent="boss", card="", error="auth_failed")], cursor=4)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    (text,) = sender.sent
    assert "@boss не может войти в Claude" in text and "put claude-token" in text and "auth_failed" not in text


def test_watch_skips_the_host_restart_a_repeated_failure_and_other_events(kd_alert, tmp_path):
    other = {"seq": 8, "kind": "notice", "card": "KD-7", "payload": {"key": "notice.exec.result", "params": {}}}
    ok = {"seq": 9, "kind": "session.changed", "card": "KD-5", "payload": {"agent": "dev", "state": "idle", "was": "working"}}
    cabinet = Cabinet([failed(5, error="host_restart"), failed(6, was="failed", error="exit 2"), other, ok], cursor=4)
    code, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert code == 0 and sender.sent == []
    assert cabinet.state["alert-watch"] == 9


def test_watch_cuts_a_long_list(kd_alert, tmp_path):
    cabinet = Cabinet([failed(n) for n in range(10, 25)], cursor=1)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    (text,) = sender.sent
    assert text.count("Сессия @dev") == 10 and text.endswith("\n… и ещё 5")


def test_watch_reads_every_page_of_the_journal(kd_alert, tmp_path, monkeypatch):
    monkeypatch.setattr(kd_alert, "WATCH_PAGE", 2)
    cabinet = Cabinet([failed(n) for n in range(2, 7)], cursor=1)
    watch(kd_alert, tmp_path, cabinet)
    assert cabinet.state["alert-watch"] == 6


def incident(seq, kind="opened", level="crit", **payload):
    base = {"incident": 3, "id": "P-3", "level": level, "value": "96%", "at": "2026-10-24T10:00:00Z"}
    if kind == "opened":
        base.update(key="app1:disk:/", server="app1", check="disk", subject="/")
    return {"seq": seq, "kind": f"incident.{kind}", "card": "", "payload": {**base, **payload}}


def test_watch_duplicates_every_new_critical_incident(kd_alert, tmp_path):
    """a new crit and warn -> crit go to Telegram on the next watch pass, a test one too."""
    test = incident(7, server="test", check="alert", subject="", key="test:alert:", id="P-4", incident=4,
                    value="ТЕСТ: проверка критичного алерта, серверы не затронуты")
    cabinet = Cabinet([incident(5), incident(6, kind="worse", id="P-2", incident=2, value="99%"), test], cursor=4)
    code, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert code == 0
    (text,) = sender.sent
    assert text == (
        "⚠️ stage\n"
        f"🔴 P-3 · app1 · disk /: 96% — {BASE}/incidents/P-3\n"
        f"🔴 P-2 · стало критичным: 99% — {BASE}/incidents/P-2\n"
        f"🔴 P-4 · test · alert: ТЕСТ: проверка критичного алерта, серверы не затронуты — {BASE}/incidents/P-4")


def test_watch_leaves_warnings_and_the_rest_of_an_incident_to_the_cabinet(kd_alert, tmp_path):
    cabinet = Cabinet([incident(5, level="warn"), incident(6, kind="worse", level="warn"),
                       incident(7, imported=True), incident(8, kind="better", level="warn"),
                       incident(9, kind="resolved", level="ok"), incident(10, kind="fix_failed")], cursor=4)
    code, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert code == 0 and sender.sent == []
    assert cabinet.state["alert-watch"] == 10


def test_watch_without_telegram_moves_on_and_keeps_the_text_in_the_journal(kd_alert, tmp_path):
    cabinet = Cabinet([failed(5)], cursor=4)
    code, sender, err = watch(kd_alert, tmp_path, cabinet, pult=False)
    assert code == 0 and sender.sent == []
    assert cabinet.state["alert-watch"] == 5 and "Сессия @dev завершилась сбоем" in err


def test_a_cabinet_that_does_not_answer_twice_in_a_row_is_duplicated_once_an_hour(kd_alert, tmp_path):
    down = Cabinet(down=True)
    _, sender, _ = watch(kd_alert, tmp_path, down)
    assert sender.sent == []  # one miss is a restart, not a hang
    _, sender, err = watch(kd_alert, tmp_path, down, now=NOW + 60)
    assert sender.sent == [f"⚠️ stage · кабинет не отвечает {kd_alert.CABINET_TIMEOUT} с\n{BASE}"]
    assert "кабинет не отвечает" in err
    _, sender, _ = watch(kd_alert, tmp_path, down, now=NOW + 120)
    assert sender.sent == []  # once an hour
    for now in range(int(NOW) + 180, int(NOW) + 60 + kd_alert.MIN_INTERVAL, 60):  # the watch runs every minute
        _, sender, _ = watch(kd_alert, tmp_path, down, now=now)
        assert sender.sent == []
    _, sender, _ = watch(kd_alert, tmp_path, down, now=NOW + 60 + kd_alert.MIN_INTERVAL)
    assert len(sender.sent) == 1  # still hanging an hour later


def test_an_answer_between_misses_starts_counting_again(kd_alert, tmp_path):
    watch(kd_alert, tmp_path, Cabinet(down=True))
    watch(kd_alert, tmp_path, Cabinet(cursor=1), now=NOW + 60)
    _, sender, _ = watch(kd_alert, tmp_path, Cabinet(down=True), now=NOW + 120)
    assert sender.sent == []


def test_a_cabinet_stopped_on_purpose_is_no_hang(kd_alert, tmp_path):
    for now in (NOW, NOW + 60, NOW + 120):
        _, sender, _ = watch(kd_alert, tmp_path, Cabinet(down=True), now=now, socket_up=False)
        assert sender.sent == []


def test_watch_mode_is_chosen_by_its_flag(kd_alert, monkeypatch):
    seen = []
    monkeypatch.setattr(kd_alert, "watch", lambda: seen.append(True) or 0)
    assert kd_alert.main(["--watch"]) == 0 and seen == [True]


def test_watch_units_run_as_root_every_minute_and_the_cabinet_installs_them():
    service = (COMMON / "systemd/digipaddock-alert-watch.service").read_text(encoding="utf-8")
    assert "Type=oneshot" in service and "ExecStart=/usr/local/bin/kd-alert --watch\n" in service
    assert "User=" not in service and "OnFailure=digipaddock-alert@digipaddock-alert-watch.service\n" in service
    timer = (COMMON / "systemd/digipaddock-alert-watch.timer").read_text(encoding="utf-8")
    assert "OnUnitActiveSec=1min" in timer
    setup = (COMMON / "install/cabinet_setup.sh").read_text(encoding="utf-8")
    units = re.search(r'^CABINET_UNITS="(.*)"$', setup, re.M).group(1).split()
    enabled = re.search(r'^ENABLED="(.*)"$', setup, re.M).group(1).split()
    assert {"digipaddock-alert-watch.service", "digipaddock-alert-watch.timer"} <= set(units) and "digipaddock-alert-watch.timer" in enabled


# --- agents that do not work (KD-9578) ------------------------------------------------------------------------------
def turn(kd_alert, agent, at, error=""):
    return {"agent": agent, "at": kd_alert.iso(at), "error": error}


def refused(kd_alert, now, agents=("dev", "analyst"), error="bwrap"):
    """Each agent's two error turns in the last minutes before ``now``."""
    return [turn(kd_alert, agent, now - minutes * 60, error) for agent in agents for minutes in (12, 3)]


def agents_incidents(cabinet):
    return [i for i in cabinet.pushed if i.get("problem", {}).get("key") == "platform:agents:down"
            or i.get("problem_key") == "platform:agents:down"]


def test_two_agents_refused_by_the_sandbox_are_one_incident(kd_alert, tmp_path):
    cabinet = Cabinet(cursor=4, turns=refused(kd_alert, NOW))
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    (item,) = agents_incidents(cabinet)
    problem = item["problem"]
    assert (item["kind"], problem["server"], problem["check"], problem["subject"], problem["level"]) == (
        "open", "platform", "agents", "down", "crit")
    assert problem["value"] == "@analyst — bwrap ×2; @dev — bwrap ×2"
    assert problem["text"] == "🔴 stage · агенты не работают: @analyst — bwrap ×2; @dev — bwrap ×2"
    assert sender.sent == []  # a new critical incident: its Telegram is the relay's, from the cabinet's journal
    cabinet.incidents = [platform_row(9, "platform:agents:down")]
    cabinet.turns += refused(kd_alert, NOW + 60, agents=("boss",))
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=NOW + 60)
    assert len(agents_incidents(cabinet)) == 1 and sender.sent == []  # still one incident, no second word


def test_an_alarm_the_cabinet_did_not_open_anew_goes_to_telegram_itself(kd_alert, tmp_path):
    class Known(Cabinet):
        def __call__(self, request):
            answer = super().__call__(request)
            if request["op"] == "monitor.push":
                answer = {"results": [{"key": i["key"], "incident": 9, "new": False} for i in request["items"]]}
            return answer

    cabinet = Known(cursor=4, turns=refused(kd_alert, NOW))
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert sender.sent == [f"🔴 stage · агенты не работают: @analyst — bwrap ×2; @dev — bwrap ×2\n{BASE}/incidents"]


@pytest.mark.parametrize("case", ["one_agent", "one_error_each", "clean_after", "too_old", "other_errors"])
def test_no_alarm_without_two_agents_down(kd_alert, tmp_path, case):
    turns = {
        "one_agent": refused(kd_alert, NOW, agents=("dev",)) + [turn(kd_alert, "dev", NOW - 60, "exit 1")],
        "one_error_each": [turn(kd_alert, "dev", NOW - 300, "exit 1"), turn(kd_alert, "analyst", NOW - 200, "bwrap")],
        "clean_after": refused(kd_alert, NOW) + [turn(kd_alert, "analyst", NOW - 60)],
        "too_old": refused(kd_alert, NOW - 20 * 60),
        "other_errors": refused(kd_alert, NOW, agents=("dev",), error="spawn_failed")
        + [turn(kd_alert, "analyst", NOW - 600, "no_key"), turn(kd_alert, "analyst", NOW - 500)],
    }[case]
    cabinet = Cabinet(cursor=4, turns=turns)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet)
    assert agents_incidents(cabinet) == [] and sender.sent == [] and "alert-agents" not in cabinet.state


def test_the_alarm_repeats_once_an_hour_and_its_end_is_one_message(kd_alert, tmp_path):
    cabinet = Cabinet(cursor=4, turns=refused(kd_alert, NOW))
    watch(kd_alert, tmp_path, cabinet)
    cabinet.incidents = [platform_row(9, "platform:agents:down")]
    for now in range(int(NOW) + 60, int(NOW) + kd_alert.MIN_INTERVAL, 60):  # the watch runs every minute
        cabinet.turns = refused(kd_alert, now)
        _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=now)
        assert sender.sent == []
    later = NOW + kd_alert.MIN_INTERVAL
    cabinet.turns = refused(kd_alert, later, agents=("dev", "analyst", "boss"), error="exit 1")
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later)
    assert sender.sent == ["🔴 stage · агенты всё ещё не работают: @analyst — exit 1 ×2; @boss — exit 1 ×2; "
                           f"@dev — exit 1 ×2\n{BASE}/incidents/P-9"]
    cabinet.pushed = []
    cabinet.turns += [turn(kd_alert, agent, later + 30) for agent in ("dev", "analyst", "boss")]
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later + 60)
    assert sender.sent == [f"✅ stage · агенты снова работают\n{BASE}/incidents/P-9"]
    assert cabinet.pushed == [{"key": "alert-watch:resolve:P-9", "kind": "resolve", "problem_key": "platform:agents:down",
                               "opened_at": "1970-01-12T12:00:00Z", "at": kd_alert.iso(later + 60)}]
    cabinet.incidents, cabinet.pushed = [], []
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later + 120)
    assert sender.sent == [] and cabinet.pushed == [] and cabinet.state["alert-agents"] is None


def test_errors_that_only_aged_out_are_no_recovery_a_clean_turn_is(kd_alert, tmp_path):
    """Agents that failed and were not run again are not working: the end needs each one's clean turn."""
    cabinet = Cabinet(cursor=4, turns=refused(kd_alert, NOW))
    watch(kd_alert, tmp_path, cabinet)
    cabinet.incidents = [platform_row(9, "platform:agents:down")]
    later = NOW + 40 * 60  # every error is out of the window, nobody ran again
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later)
    assert sender.sent == [] and cabinet.state["alert-agents"]["agents"] == ["analyst", "dev"]
    cabinet.turns.append(turn(kd_alert, "dev", later + 30))
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later + 60)
    assert sender.sent == [] and cabinet.state["alert-agents"]["agents"] == ["analyst"]
    cabinet.turns.append(turn(kd_alert, "analyst", later + 90))
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later + 120)
    assert sender.sent == [f"✅ stage · агенты снова работают\n{BASE}/incidents/P-9"]
    assert cabinet.state["alert-agents"] is None


def test_the_end_waits_for_the_incidents_to_be_read(kd_alert, tmp_path):
    """A pass that could not list the platform's incidents does not end the alarm: it would leave P-n open."""
    class Blind(Cabinet):
        blind = False

        def __call__(self, request):
            if self.blind and request["op"] == "incident.list":
                self.calls.append(request)
                raise Unavailable()
            return super().__call__(request)

    cabinet = Blind(cursor=4, turns=refused(kd_alert, NOW))
    watch(kd_alert, tmp_path, cabinet)
    cabinet.incidents = [platform_row(9, "platform:agents:down")]
    cabinet.turns += [turn(kd_alert, agent, NOW + 30) for agent in ("dev", "analyst")]
    cabinet.blind = True
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=NOW + 60)
    assert sender.sent == [] and cabinet.state["alert-agents"] is not None
    assert [i["kind"] for i in agents_incidents(cabinet)] == ["open"]  # nothing closed blind
    cabinet.blind = False
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=NOW + 120)
    assert sender.sent == [f"✅ stage · агенты снова работают\n{BASE}/incidents/P-9"]
    assert agents_incidents(cabinet)[-1]["kind"] == "resolve" and cabinet.state["alert-agents"] is None


def test_the_state_is_written_after_the_word_so_a_failure_says_it_again(kd_alert, tmp_path):
    class Broken(Cabinet):
        def __call__(self, request):
            if request["op"] == "monitor.push":
                raise RuntimeError("a bug")
            return super().__call__(request)

    cabinet = Broken(cursor=4, turns=refused(kd_alert, NOW))
    with pytest.raises(RuntimeError):
        watch(kd_alert, tmp_path, cabinet)
    assert "alert-agents" not in cabinet.state  # the next pass starts the alarm again


def test_one_agent_left_down_keeps_the_alarm_on_and_silent(kd_alert, tmp_path):
    cabinet = Cabinet(cursor=4, turns=refused(kd_alert, NOW))
    watch(kd_alert, tmp_path, cabinet)
    cabinet.turns += [turn(kd_alert, "analyst", NOW + 30)]
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=NOW + 60)
    assert sender.sent == [] and cabinet.state["alert-agents"] is not None


@pytest.mark.parametrize("row", [platform_row(9, "platform:agents:down", status="acknowledged"),
                                 platform_row(9, "platform:agents:down", muted_until="1970-01-12T15:00:00Z")])
def test_an_acknowledged_or_muted_alarm_does_not_repeat(kd_alert, tmp_path, row):
    cabinet = Cabinet(cursor=4, turns=refused(kd_alert, NOW))
    watch(kd_alert, tmp_path, cabinet)
    cabinet.incidents = [row]
    later = NOW + kd_alert.MIN_INTERVAL
    cabinet.turns = refused(kd_alert, later)
    _, sender, _ = watch(kd_alert, tmp_path, cabinet, now=later)
    assert sender.sent == []


def test_a_cabinet_without_the_turns_leaves_the_rest_of_the_watch(kd_alert, tmp_path):
    class Older(Cabinet):
        def __call__(self, request):
            if request["op"] == "agents.turns":
                raise type("ApiError", (Exception,), {"kind": "invalid"})("unknown operation")
            return super().__call__(request)

    cabinet = Older([failed(5)], cursor=4)
    code, sender, err = watch(kd_alert, tmp_path, cabinet)
    assert code == 0 and len(sender.sent) == 1 and "the agents' turns are not read (invalid" in err


def test_a_dry_run_prints_the_moments_of_a_past_span_and_sends_nothing(kd_alert, monkeypatch):
    start = 1_796_258_000  # 2026-12-03T00:33:20Z
    turns = []
    for at in range(start + 300, start + 7200, 300):  # every five minutes both fail, for two hours
        turns += [turn(kd_alert, "dev", at, "bwrap"), turn(kd_alert, "analyst", at + 10, "exit 1")]
    turns += [turn(kd_alert, agent, start + 7500) for agent in ("dev", "analyst")]
    cabinet = Cabinet(turns=turns)
    monkeypatch.setattr(kd_alert, "AGENTS_SPAN", 3600)  # a long span is read in parts
    out = io.StringIO()
    code = kd_alert.dry_run("2026-12-03T03:33+03:00", "2026-12-03T06:00+03:00", cabinet, out, "stage")
    assert code == 0
    assert out.getvalue().splitlines() == [
        "2026-12-03T03:44+03:00 🔴 stage · агенты не работают: @analyst — exit 1 ×2; @dev — bwrap ×2",
        "2026-12-03T04:44+03:00 🔴 stage · агенты всё ещё не работают: @analyst — exit 1 ×6; @dev — bwrap ×6",
        "2026-12-03T05:39+03:00 ✅ stage · агенты снова работают",
        "48 turns, 3 moments",
    ]
    # three reads of an hour from 30 minutes before the span: nothing opened, sent or recorded
    assert {c["op"] for c in cabinet.calls} == {"agents.turns"} and len(cabinet.calls) == 3


@pytest.mark.parametrize("argv", [["--agents-down"], ["--agents-down", "2026-12-03T03:31", "2026-12-03T12:10"],
                                  ["--agents-down", "вчера", "сегодня"]])
def test_a_dry_run_needs_two_moments_with_a_zone(kd_alert, monkeypatch, argv):
    monkeypatch.setattr(kd_alert, "cabinet_caller", lambda: Cabinet())
    err = io.StringIO()
    assert kd_alert.main(argv, stderr=err) == 2 and "usage: kd-alert --agents-down" in err.getvalue()


# --- a timer job whose remote went away (a forge rebooting) waits for its next run ------------------------------

LOST_REMOTE = (
    "kd-mirror: git fetch: System is going down. Unprivileged users are not permitted to log in anymore. "
    "For technical details, see pam_nologin(8).\n"
    "Connection closed by 203.0.113.10 port 22\n"
    "fatal: Could not read from remote repository.\n"
)


def test_a_timer_job_that_lost_its_remote_waits_for_the_next_run(kd_alert, tmp_path):
    asked = []
    code, desk, sender, err = run(kd_alert, tmp_path, argv=("digipaddock-mirror",),
                                  journal=lambda unit, inv=None: LOST_REMOTE,
                                  retry=lambda unit, now: asked.append((unit, now)) or True)
    assert code == 0 and desk.opened == [] and desk.posted == [] and sender.sent == []
    assert asked == [("digipaddock-mirror.service", NOW)]
    assert "digipaddock-mirror.service" in err and "System is going down" in err


def test_a_lost_remote_for_longer_than_the_grace_alerts(kd_alert, tmp_path):
    _, desk, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-mirror",), journal=lambda unit, inv=None: LOST_REMOTE,
                        retry=lambda unit, now: False)
    assert [p["key"] for p in desk.problems] == ["platform:unit:digipaddock-mirror.service"]


def test_a_failure_of_another_kind_alerts_at_once(kd_alert, tmp_path):
    """A scanner's finding, a broken config: the next run would not mend it."""
    asked = []
    _, desk, _, _ = run(kd_alert, tmp_path, argv=("digipaddock-mirror",),
                        journal=lambda unit, inv=None: "kd-mirror: a scanner found a secret in abc123\n",
                        retry=lambda unit, now: asked.append(unit) or True)
    assert len(desk.opened) == 1 and asked == []


@pytest.mark.parametrize("triggered, success_age, expected", [
    ("digipaddock-mirror.timer", 5 * 60, True),
    ("digipaddock-mirror.timer", 25 * 60, False),  # down for longer than the grace: the owner hears of it
    ("digipaddock-mirror.timer", None, False),  # no success in the journal
    ("digipaddock-cabinet.socket digipaddock-cabinet-http.socket", 60, False),  # a service is no timer job
    ("", 60, False),
])
def test_the_retry_rule_reads_systemd(kd_alert, monkeypatch, triggered, success_age, expected):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if argv[:2] == ["systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, f"TriggeredBy={triggered}\n", "")
        line = "" if success_age is None else f"{NOW - success_age:.6f} stage systemd[1]: x: Deactivated successfully.\n"
        return subprocess.CompletedProcess(argv, 0, line, "")

    monkeypatch.setattr(kd_alert.subprocess, "run", fake_run)
    assert kd_alert.timer_job_ok_lately("digipaddock-mirror.service", NOW) is expected
    journal = [a for a in calls if a[0] == "journalctl"]
    assert not journal or "MESSAGE_ID=" + kd_alert.SUCCESS_ID in journal[0]


def test_the_retry_rule_without_systemd_is_no_retry(kd_alert, monkeypatch):
    def broken(*a, **kw):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(kd_alert.subprocess, "run", broken)
    assert kd_alert.timer_job_ok_lately("digipaddock-mirror.service", NOW) is False
