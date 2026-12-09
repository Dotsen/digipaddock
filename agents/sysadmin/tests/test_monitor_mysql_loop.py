"""The crash loop of MySQL that the monitor slept through (08.12): restarts by Uptime, NRestarts of required units,
crash lines of error.log, the data flow and the journal's depth (KD-9632)."""

import copy
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gate import agent_ro_gate as gate
from kd import monitor_settings as ms
from sysadmin.monitor import checks, runner
from sysadmin.monitor.model import load_config
from sysadmin.monitor.registry import Registry, _new_state

UTC3 = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 9, 0, 30, tzinfo=UTC3)
CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "monitor-config.json")
PROD = "example-prod"
UPTIME = (0, " 00:30:05 up 3 days,  1 user,  load average: 0.1, 0.1, 0.1\n", "")
ERRLOG, ROTATED = CFG["mysql"]["error_log"]["files"]
ASSERT = (
    "{} 38 [ERROR] [MY-013183] [InnoDB] Assertion failure: btr0pcur.cc:337:btr_page_get_prev(next_page, mtr) "
    "== get_block()->page.id.page_no() thread 125432314640064"
)


def lv(observations):
    return {o.subject: o.level for o in observations}


def find(results, check, server=PROD):
    return [r for r in results if r.server == server and r.check == check]


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Prod:
    """A fake ssh-ro of the database server: MySQL's status, the required units, error.log, the data flow, the journal.
    Everything else answers empty. The fields are the server's state at the next tick."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.uptime, self.nrestarts, self.active = 900000, 0, "active"
        self.errlog, self.rotated = (
            "",
            None,
        )  # the matching lines of error.log and error.log.1.gz (None — no file)
        self.mysql = (0, None, "")  # (rc, None, err): None — answer by the SQL
        self.flow_age_s, self.journal_oldest = 60, None
        self.calls = []

    def __call__(self, alias, argv, timeout):
        cmd = " ".join(argv)
        self.calls.append((alias, list(argv)))
        if cmd == "uptime":
            return UPTIME
        if argv[0] == "mysql":
            rc, _, err = self.mysql
            if rc:
                return rc, "", err
            sql = argv[-1]
            if sql == runner.MYSQL_STATUS:
                return 0, f"Threads_connected\t25\nUptime\t{self.uptime}\n", ""
            if sql == runner.MYSQL_VARS:
                return 0, "max_connections\t500\n", ""
            if "ingested_utc" in sql:
                return 0, f"{self.flow_age_s}\n", ""
            return 0, "", ""
        if argv[:3] == runner.UNITS_SHOW[:3]:
            blocks = [
                f"Id={u}\nLoadState=loaded\nActiveState={self.active}\nNRestarts={self.nrestarts}\n"
                for u in argv[4:]
            ]
            return 0, "\n".join(blocks), ""
        if argv[0] in ("grep", "zgrep"):
            path = argv[-1]
            text = self.errlog if path == ERRLOG else self.rotated
            if text is None:
                return 2, "", f"grep: {path}: No such file or directory"
            return (0 if text else 1), text, ""
        if argv == runner.JOURNAL_OLDEST:
            if self.journal_oldest is None:
                return 0, "", ""
            return (
                0,
                f"{self.journal_oldest.timestamp():.6f} prod systemd[1]: Started x.\n",
                "",
            )
        return 0, "", ""


def prod_cfg(**extra):
    cfg = copy.deepcopy(CFG)
    cfg["units_required"] = {PROD: ["mysql.service"]}
    cfg.update(extra)
    return cfg


def tick(cfg, state, ssh, minutes, registry=None):
    res = runner.collect(
        cfg, at(minutes), state, runner.time.monotonic() + 1000, ssh=ssh, servers=[PROD]
    )
    events = registry.observe(res, at(minutes)) if registry else []
    return res, events


def crits(events):
    return sorted(
        {
            (e.check, e.subject)
            for e in events
            if e.level == "crit" and e.kind in ("open", "worse")
        }
    )


# --- AC1: the scenario of 08.12 ------------------------------------------------------------------------------


@pytest.mark.parametrize("with_errlog", [True, False])
def test_the_crash_loop_of_0812_is_crit_by_the_second_tick(with_errlog):
    """mysqld dies every 30 s and Restart=on-failure brings it back: every connection of a tick succeeds, the unit is
    active or activating, never failed. The monitor's tick (5 min) sees Uptime < 300 s each time and NRestarts grow.
    With Assertion failure lines in error.log — crit on the first tick of the loop; without them — on the second."""
    cfg = prod_cfg()
    state = _new_state(NOW.date())
    registry = Registry(
        state, close_after=cfg["close_after"], every_min=cfg["every_min"]
    )
    prod = Prod(cfg)
    res, events = tick(cfg, state, prod, 0, registry)  # healthy: the base
    assert crits(events) == []
    assert lv(find(res, "mysql")[0].observations)["up"] == "ok"

    prod.uptime, prod.nrestarts = 25, 10  # the loop began between the ticks
    if with_errlog:
        prod.errlog = ASSERT.format(stamp(at(2))) + "\n"
    res, events = tick(cfg, state, prod, 5, registry)
    first = crits(events)
    assert lv(find(res, "mysql")[0].observations)["restart"] == "warn"
    assert lv(find(res, "units")[0].observations)["restarts:mysql.service"] == "warn"
    if with_errlog:
        assert first == [("errlog", "-")]
        text = state["problems"][f"{PROD}:errlog:-"]["text"]
        assert "Assertion failure: btr0pcur.cc:337" in text
    else:
        assert first == []

    prod.uptime, prod.nrestarts, prod.active = 12, 20, "activating"
    if with_errlog:
        prod.errlog += ASSERT.format(stamp(at(9))) + "\n"
    res, events = tick(cfg, state, prod, 10, registry)
    open_crit = sorted(k for k, p in state["problems"].items() if p["level"] == "crit")
    assert f"{PROD}:mysql:restart" in open_crit
    assert f"{PROD}:units:restarts:mysql.service" in open_crit
    assert ("mysql", "restart") in crits(events)
    assert "цикле падений" in state["problems"][f"{PROD}:mysql:restart"]["text"]


# --- AC2: restarts by Uptime ---------------------------------------------------------------------------------


def test_one_restart_is_one_warn_and_two_of_three_samples_are_crit():
    s = None
    obs, s = checks.mysql_restart(
        PROD, 1000, s, at(0)
    )  # the first sample is only the base
    assert obs == [] and s["flags"] == []
    obs, s = checks.mysql_restart(PROD, 1300, s, at(5))
    assert lv(obs) == {"restart": "ok"}
    obs, s = checks.mysql_restart(PROD, 120, s, at(10))  # restarted 2 min ago
    assert (
        lv(obs) == {"restart": "warn"}
        and obs[0].text == "MySQL перезапускался, Uptime 120 с"
    )
    obs, s = checks.mysql_restart(PROD, 420, s, at(15))  # then it grows
    assert lv(obs) == {"restart": "ok"}
    obs, s = checks.mysql_restart(PROD, 720, s, at(20))
    assert lv(obs) == {"restart": "ok"}

    obs, s = checks.mysql_restart(PROD, 60, s, at(25))
    assert lv(obs) == {"restart": "warn"}
    obs, s = checks.mysql_restart(PROD, 360, s, at(30))  # 1 of 3
    assert lv(obs) == {"restart": "ok"}
    obs, s = checks.mysql_restart(
        PROD, 30, s, at(35)
    )  # restarts on 2 of the last 3 samples
    assert lv(obs) == {"restart": "crit"}
    assert (
        obs[0].text
        == "MySQL в цикле падений: перезапуски на 2 из 3 последних замеров, Uptime 30 с"
    )


def test_a_restart_is_uptime_below_the_previous_or_below_the_time_since_it():
    base = {"uptime": 100, "at": at(0).isoformat(), "flags": []}
    assert lv(
        checks.mysql_restart(PROD, 90, base, at(0) + timedelta(seconds=30))[0]
    ) == {"restart": "warn"}
    assert lv(checks.mysql_restart(PROD, 250, base, at(5))[0]) == {
        "restart": "warn"
    }  # 250 < 300 s since
    assert lv(checks.mysql_restart(PROD, 400, base, at(5))[0]) == {"restart": "ok"}
    # a broken or future sample is no verdict: it becomes the base
    assert checks.mysql_restart(PROD, 10, {"uptime": "x"}, at(5))[0] == []
    assert (
        checks.mysql_restart(PROD, 10, dict(base, at=at(9).isoformat()), at(5))[0] == []
    )


def test_the_monitor_reads_uptime_in_the_same_status_call():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    tick(prod.cfg, state, prod, 0)
    sqls = [argv[-1] for alias, argv in prod.calls if argv[0] == "mysql"]
    assert sqls.count(runner.MYSQL_STATUS) == 1 and "Uptime" in runner.MYSQL_STATUS
    assert state["mysql_uptime"][PROD]["uptime"] == 900000
    obs = find(tick(prod.cfg, state, prod, 5)[0], "mysql")[0].observations
    assert lv(obs) == {
        "query": "ok",
        "mdl": "ok",
        "conn": "ok",
        "up": "ok",
        "restart": "ok",
    }


def test_mysql_down_keeps_the_restart_samples():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    tick(prod.cfg, state, prod, 0)
    before = dict(state["mysql_uptime"][PROD])
    prod.mysql = (
        1,
        None,
        "ERROR 2002 (HY000): Can't connect to local MySQL server through socket",
    )
    res, _ = tick(prod.cfg, state, prod, 5)
    assert lv(find(res, "mysql")[0].observations) == {"up": "crit"}
    assert state["mysql_uptime"][PROD] == before


# --- AC3: NRestarts of required units ------------------------------------------------------------------------


def _states(n, unit="mysql.service"):
    return {
        unit: {
            "Id": unit,
            "LoadState": "loaded",
            "ActiveState": "active",
            "NRestarts": str(n),
        }
    }


def test_nrestarts_growth_once_warn_twice_crit_and_a_drop_is_a_new_base():
    cfg = prod_cfg()
    obs, s = checks.unit_restarts(PROD, _states(2), None, cfg)
    assert obs == [] and s == {"mysql.service": {"n": 2, "grew": 0}}
    obs, s = checks.unit_restarts(PROD, _states(2), s, cfg)
    assert obs == []
    obs, s = checks.unit_restarts(PROD, _states(3), s, cfg)
    assert lv(obs) == {"restarts:mysql.service": "warn"}
    assert obs[0].text == "юнит mysql.service перезапускался: NRestarts 2→3"
    obs, s = checks.unit_restarts(PROD, _states(7), s, cfg)
    assert (
        lv(obs) == {"restarts:mysql.service": "crit"}
        and "2 замера подряд" in obs[0].text
    )
    obs, s = checks.unit_restarts(PROD, _states(7), s, cfg)  # it stopped growing
    assert obs == []
    obs, s = checks.unit_restarts(
        PROD, _states(0), s, cfg
    )  # reset (a reboot): no alarm, a new base
    assert obs == [] and s["mysql.service"] == {"n": 0, "grew": 0}
    obs, s = checks.unit_restarts(PROD, _states(1), s, cfg)
    assert lv(obs) == {"restarts:mysql.service": "warn"}


def test_nrestarts_only_of_required_units_and_only_with_a_number():
    cfg = prod_cfg()
    s = {"mysql.service": {"n": 1, "grew": 0}}
    assert checks.unit_restarts(PROD, _states(5, "nginx.service"), s, cfg) == ([], {})
    states = {
        "mysql.service": {
            "Id": "mysql.service",
            "ActiveState": "active",
            "NRestarts": "[not set]",
        }
    }
    assert checks.unit_restarts(PROD, states, s, cfg) == ([], {})


def test_the_units_check_asks_systemd_for_nrestarts_through_the_gate():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    tick(prod.cfg, state, prod, 0)
    shows = [argv for alias, argv in prod.calls if argv[:2] == ["systemctl", "show"]]
    assert shows == [runner.UNITS_SHOW + ["mysql.service"]]
    gate.check(shlex.join(shows[0]))
    assert state["unit_restarts"][PROD] == {"mysql.service": {"n": 0, "grew": 0}}


# --- AC4: crash lines of error.log ---------------------------------------------------------------------------


def test_errlog_first_run_only_remembers_then_new_lines_are_crit_once():
    old = ASSERT.format(stamp(at(-60))) + "\n"
    obs, mark = checks.errlog(PROD, old, None)
    assert obs == [] and mark == at(-60).astimezone(timezone.utc).isoformat()
    obs, mark = checks.errlog(PROD, old, mark)  # already shown
    assert lv(obs) == {"-": "ok"}
    line = ASSERT.format(stamp(at(1)))
    obs, mark2 = checks.errlog(PROD, old + line + "\n", mark)
    assert (
        lv(obs) == {"-": "crit"}
        and obs[0].text.endswith(line[:300])
        and "1 новых строк" in obs[0].text
    )
    assert lv(checks.errlog(PROD, old + line + "\n", mark2)[0]) == {"-": "ok"}
    assert checks.errlog(PROD, "", None) == (
        [],
        "",
    )  # an empty log on the first run: every later line is new
    assert lv(checks.errlog(PROD, line, "")[0]) == {"-": "crit"}


def test_errlog_reads_offsets_fractions_and_skips_lines_without_time():
    mark = datetime(2026, 12, 8, 21, 33, 54, tzinfo=timezone.utc).isoformat()
    same = "2026-12-08T21:33:54Z 1 [ERROR] corrupt page\n"  # no fraction: not newer than the mark
    later = "2026-12-09T00:33:55+03:00 1 [ERROR] corrupt page\n"  # an offset: one second later
    junk = "[ERROR] corrupt page without time\n"
    obs, new = checks.errlog(PROD, same + junk, mark)
    assert lv(obs) == {"-": "ok"} and new == mark
    obs, new = checks.errlog(PROD, same + later, mark)
    assert lv(obs) == {"-": "crit"} and new > mark


def test_errlog_cut_by_the_gate_is_crit_by_itself():
    obs, _ = checks.errlog(
        PROD,
        ASSERT.format(stamp(at(-1))) + "\n" + runner.TRUNC_MARK + "1 МиБ]\n",
        None,
        cut=True,
    )
    assert lv(obs) == {"cut": "crit"}


def test_errlog_in_the_tick_rotation_and_a_missing_rotated_file():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    prod.errlog = ASSERT.format(stamp(at(-10))) + "\n"
    res, _ = tick(
        prod.cfg, state, prod, 0
    )  # the first run: .1.gz missing, the old line is only remembered
    assert find(res, "errlog")[0].ran and find(res, "errlog")[0].observations == []
    greps = [argv for alias, argv in prod.calls if argv[0] in ("grep", "zgrep")]
    pattern = CFG["mysql"]["error_log"]["pattern"]
    assert greps == [
        ["grep", "-h", "-E", "-e", pattern, ERRLOG],
        ["zgrep", "-h", "-E", "-e", pattern, ROTATED],
    ]
    for argv in greps:
        gate.check(shlex.join(argv))
    # 00:00 rotated the log right after a line the monitor never saw: it is in error.log.1.gz now
    prod.rotated = prod.errlog + ASSERT.format(stamp(at(2))) + "\n"
    prod.errlog = ""
    obs = find(tick(prod.cfg, state, prod, 5)[0], "errlog")[0].observations
    assert lv(obs) == {"-": "crit"} and "1 новых строк" in obs[0].text
    assert lv(find(tick(prod.cfg, state, prod, 10)[0], "errlog")[0].observations) == {
        "-": "ok"
    }


def test_errlog_unreadable_is_no_data_and_counts_for_health():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    prod.errlog = None  # the log itself is missing: not "no crash"
    res, _ = tick(prod.cfg, state, prod, 0)
    assert find(res, "errlog")[0].ran is False
    assert state["sec"]["fails"][PROD]["errlog"]["n"] == 1


def test_errlog_runs_even_with_mysql_down_and_only_with_its_files():
    prod = Prod(prod_cfg())
    prod.mysql = (1, None, "ERROR 2002 (HY000): Can't connect")
    res, _ = tick(prod.cfg, _new_state(NOW.date()), prod, 0)
    assert find(res, "errlog")[0].ran
    cfg = prod_cfg()
    del cfg["mysql"]["error_log"]
    res, _ = tick(cfg, _new_state(NOW.date()), Prod(cfg), 0)
    assert not find(res, "errlog")


@pytest.mark.parametrize(
    "bad",
    [
        {"files": [], "pattern": "x"},
        {"files": ["/etc/shadow"], "pattern": "x"},
        {"files": ["/var/log/../etc/x"], "pattern": "x"},
        {"files": ["/var/log/mysql/error.log"], "pattern": "("},
        {"files": ["/var/log/mysql/error.log"]},
    ],
)
def test_errlog_config_is_checked(tmp_path, bad):
    import json

    cfg = prod_cfg()
    cfg["mysql"]["error_log"] = bad
    (tmp_path / "c.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="mysql.error_log"):
        load_config(tmp_path / "c.json")


# --- AC5: the data flow --------------------------------------------------------------------------------------


def test_dataflow_older_than_the_threshold_is_crit():
    assert lv(checks.dataflow(PROD, "900\n", CFG, NOW)) == {"-": "ok"}  # 15 min
    obs = checks.dataflow(PROD, "960\n", CFG, NOW)
    assert (
        lv(obs) == {"-": "crit"}
        and obs[0].text == "последняя запись в app_rest_status 16 мин назад (порог 15)"
    )
    assert lv(checks.dataflow(PROD, "NULL\n", CFG, NOW)) == {"-": "crit"}
    assert checks.dataflow(PROD, "", CFG, NOW) == []


def test_dataflow_query_uses_the_index_order_and_mysql_down_gives_no_incident_of_its_own():
    prod = Prod(prod_cfg())
    prod.flow_age_s = 1200
    res, _ = tick(prod.cfg, _new_state(NOW.date()), prod, 0)
    assert lv(find(res, "dataflow")[0].observations) == {"-": "crit"}
    sql = [
        argv
        for alias, argv in prod.calls
        if argv[0] == "mysql" and "ingested_utc" in argv[-1]
    ]
    assert sql == [
        [
            "mysql",
            "-N",
            "-e",
            "SELECT TIMESTAMPDIFF(SECOND, ingested_utc, UTC_TIMESTAMP()) "
            "FROM app_rest_status ORDER BY ingested_utc DESC LIMIT 1",
        ]
    ]
    assert "MAX(" not in sql[0][-1]
    gate.check(shlex.join(sql[0]))
    prod.mysql = (1, None, "ERROR 2003 (HY000): Can't connect to MySQL server")
    res, _ = tick(prod.cfg, _new_state(NOW.date()), prod, 0)
    assert (
        find(res, "dataflow")[0].ran is False
        and find(res, "dataflow")[0].observations == []
    )
    assert lv(find(res, "mysql")[0].observations) == {
        "up": "crit"
    }  # the one incident: MySQL is down


def test_dataflow_table_and_column_names_are_checked(tmp_path):
    import json

    cfg = prod_cfg()
    cfg["dataflow"] = dict(cfg["dataflow"], column="x) OR 1")
    (tmp_path / "c.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="dataflow.column"):
        load_config(tmp_path / "c.json")


# --- AC6: the journal's depth and the settings ---------------------------------------------------------------


def test_journal_shorter_than_the_threshold_is_warn():
    line = (
        f"{(NOW - timedelta(minutes=30)).timestamp():.6f} prod systemd[1]: Started x.\n"
    )
    obs = checks.journal(PROD, line, CFG, NOW)
    assert (
        lv(obs) == {"-": "warn"}
        and obs[0].text == "журнал systemd хранит 0.5 ч (порог 24 ч)"
    )
    line = (
        f"{(NOW - timedelta(hours=30)).timestamp():.6f} prod systemd[1]: Started x.\n"
    )
    assert lv(checks.journal(PROD, line, CFG, NOW)) == {"-": "ok"}
    assert checks.journal(PROD, "-- No entries --\n", CFG, NOW) == []


def test_journal_runs_hourly_on_its_servers_only():
    prod = Prod(prod_cfg())
    prod.journal_oldest = NOW - timedelta(hours=2)
    state = _new_state(NOW.date())
    res, _ = tick(prod.cfg, state, prod, 0)
    assert lv(find(res, "journal")[0].observations) == {"-": "warn"}
    gate.check(shlex.join(runner.JOURNAL_OLDEST))
    res, _ = tick(prod.cfg, state, prod, 5)
    assert find(res, "journal")[0].ran is False  # once in every_min.journal
    res, _ = tick(prod.cfg, state, prod, 60)
    assert find(res, "journal")[0].ran
    res = runner.collect(
        prod.cfg,
        NOW,
        _new_state(NOW.date()),
        runner.time.monotonic() + 1000,
        ssh=Prod(prod.cfg),
        servers=["node-f"],
    )
    assert not find(res, "journal", "node-f")


def test_journal_without_the_right_to_read_it_all_is_no_data():
    prod = Prod(prod_cfg())
    state = _new_state(NOW.date())
    hint = (
        "Hint: You are currently not seeing messages from other users and the system.\n"
    )
    orig = prod.__call__

    def ssh(alias, argv, timeout):
        return (
            (0, hint, "")
            if argv == runner.JOURNAL_OLDEST
            else orig(alias, argv, timeout)
        )

    res = runner.collect(
        prod.cfg, NOW, state, runner.time.monotonic() + 1000, ssh=ssh, servers=[PROD]
    )
    assert find(res, "journal")[0].ran is False
    assert (
        state["sec"]["fails"][PROD]["journal"]["why"] == "нет права читать весь журнал"
    )


def test_the_new_checks_and_thresholds_are_in_the_cabinets_settings():
    keys = {e["key"] for e in ms.describe()}
    assert {"dataflow.max_age_min", "journal.min_hours", "every_min.journal"} <= keys
    assert {"errlog", "dataflow", "journal"} <= set(ms.CHECKS)
    assert {"errlog", "dataflow", "journal", "mysql"} <= ms.planned(CFG, PROD)
    assert not {"errlog", "dataflow", "journal"} & ms.planned(CFG, "node-f")
    assert ms.weakens("dataflow.max_age_min", 15, 30) and ms.weakens(
        "journal.min_hours", 24, 12
    )
    assert not ms.weakens("journal.min_hours", 24, 48)
    assert (
        ms.lookup(CFG, "journal.min_hours") == 24
        and ms.lookup(CFG, "dataflow.max_age_min") == 15
    )


def test_a_new_check_switched_off_does_not_run():
    cfg = ms.merge(
        prod_cfg(),
        [
            {
                "key": "disabled_checks",
                "server": PROD,
                "value": ["errlog", "dataflow", "journal"],
            }
        ],
    )
    prod = Prod(cfg)
    prod.flow_age_s, prod.errlog = 9999, ASSERT.format(stamp(at(-1))) + "\n"
    res, _ = tick(cfg, _new_state(NOW.date()), prod, 0)
    for check in ("errlog", "dataflow", "journal"):
        assert find(res, check)[0].ran is False, check
    assert not any(
        argv[0] in ("grep", "zgrep", "journalctl") for alias, argv in prod.calls
    )
    thresholds = ms.merge(
        prod_cfg(), [{"key": "dataflow.max_age_min", "server": "", "value": 30}]
    )
    assert lv(checks.dataflow(PROD, "1200\n", thresholds, NOW)) == {"-": "ok"}


def test_the_status_command_passes_the_gate():
    gate.check(shlex.join(["mysql", "-N", "-e", runner.MYSQL_STATUS]))
