"""agent-typed-op — one root cron line, one sysctl/logrotate file, the target's script switch."""

import hashlib
import io
import json
import os
import time
from pathlib import Path

import pytest

from gate import agent_typed_op as op


@pytest.fixture
def roots(tmp_path, monkeypatch):
    sysctl, logrotate, copies = (
        tmp_path / "sysctl.d",
        tmp_path / "logrotate.d",
        tmp_path / "root",
    )
    for folder in (sysctl, logrotate, copies):
        folder.mkdir()
    monkeypatch.setattr(op, "DIRS", (str(sysctl), str(logrotate)))
    monkeypatch.setattr(op, "COPIES", str(copies))
    return sysctl, logrotate, copies


class Crontab:
    def __init__(self, data=b""):
        self.data, self.writes = data, []

    def read(self):
        return self.data

    def write(self, data):
        self.writes.append(data)
        self.data = data


def test_cron_set_adds_then_replaces_the_cards_one_line(roots):
    tab = Crontab(b"0 1 * * * /opt/other.sh\n")
    said = op.cron(["KD-7", "set", "*/5 * * * * /opt/a.sh"], tab.read, tab.write)
    assert "добавлена" in said
    assert tab.data == b"0 1 * * * /opt/other.sh\n*/5 * * * * /opt/a.sh # kd:KD-7\n"
    assert (
        roots[2] / "kd-7" / "crontab.before"
    ).read_bytes() == b"0 1 * * * /opt/other.sh\n"
    said = op.cron(["KD-7", "set", "*/10 * * * * /opt/a.sh"], tab.read, tab.write)
    assert "заменена" in said
    assert tab.data == b"0 1 * * * /opt/other.sh\n*/10 * * * * /opt/a.sh # kd:KD-7\n"
    # the copy is the state before the card's first change
    assert (
        roots[2] / "kd-7" / "crontab.before"
    ).read_bytes() == b"0 1 * * * /opt/other.sh\n"
    assert "без изменений" in op.cron(
        ["KD-7", "set", "*/10 * * * * /opt/a.sh"], tab.read, tab.write
    )
    assert len(tab.writes) == 2


def test_cron_remove_takes_only_the_cards_line(roots):
    tab = Crontab(b"# keep\n1 2 * * * /x # kd:KD-8\n3 4 * * * /y # kd:KD-9\n")
    assert "убрана" in op.cron(["KD-8", "remove"], tab.read, tab.write)
    assert tab.data == b"# keep\n3 4 * * * /y # kd:KD-9\n"
    assert "без изменений" in op.cron(["KD-8", "remove"], tab.read, tab.write)
    assert op.cron(["KD-9", "remove"], tab.read, tab.write) and tab.data == b"# keep\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["KD-7", "set"],
        ["KD-7", "remove", "x"],
        ["7", "set", "* * * * * a"],
        ["KD-7", "set", "a\nb"],
        ["KD-7", "set", "* * * * * a # kd:KD-1"],
        ["KD-7", "drop"],
    ],
)
def test_cron_refuses_a_malformed_step(roots, argv):
    tab = Crontab()
    with pytest.raises(op.Refuse):
        op.cron(argv, tab.read, tab.write)
    assert tab.writes == []


def test_cron_refuses_two_lines_of_one_card(roots):
    tab = Crontab(b"1 * * * * /a # kd:KD-7\n2 * * * * /b # kd:KD-7\n")
    with pytest.raises(op.Refuse, match="несколько"):
        op.cron(["KD-7", "set", "* * * * * /c"], tab.read, tab.write)


def test_file_set_writes_keeps_the_old_one_and_loads_sysctl(roots):
    sysctl = roots[0]
    loaded = []
    target = sysctl / "60-kd.conf"
    said = op.drop(
        [str(sysctl), "60-kd.conf", "KD-5", "set", "vm.swappiness = 10"],
        load=lambda argv: loaded.append(argv) or (0, b"", b""),
    )
    assert (
        target.read_text() == "vm.swappiness = 10\n"
        and oct(target.stat().st_mode & 0o777) == "0o644"
    )
    assert "записан" in said and loaded == [["sysctl", "-p", str(target)]]
    op.drop(
        [str(sysctl), "60-kd.conf", "KD-5", "set", "vm.swappiness = 20\n"],
        load=lambda argv: (0, b"", b""),
    )
    assert target.read_text() == "vm.swappiness = 20\n"
    assert (
        roots[2] / "kd-5" / "60-kd.conf.before"
    ).read_text() == "vm.swappiness = 10\n"
    assert not list(sysctl.glob(".*kd-new"))


def test_file_remove_and_logrotate(roots):
    logrotate = roots[1]
    path = logrotate / "app"
    path.write_text("/var/log/app.log {\n daily\n}\n")
    said = op.drop([str(logrotate), "app", "KD-6", "remove"])
    assert "убран" in said and not path.exists()
    assert (
        roots[2] / "kd-6" / "app.before"
    ).read_text() == "/var/log/app.log {\n daily\n}\n"
    assert "без изменений" in op.drop([str(logrotate), "app", "KD-6", "remove"])
    assert "записан" in op.drop(
        [str(logrotate), "app", "KD-6", "set", "/var/log/b.log {\n weekly\n}\n"]
    )


def test_file_refuses_another_directory_a_path_or_a_link(roots, tmp_path):
    with pytest.raises(op.Refuse, match="каталог"):
        op.drop(["/etc/cron.d", "x", "KD-1", "set", "x"])
    with pytest.raises(op.Refuse, match="имя"):
        op.drop([str(roots[1]), "../x", "KD-1", "set", "x"])
    (tmp_path / "elsewhere").write_text("secret")
    (roots[1] / "link").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(op.Refuse, match="не обычный"):
        op.drop([str(roots[1]), "link", "KD-1", "set", "x"])
    assert (tmp_path / "elsewhere").read_text() == "secret"


def test_a_failed_sysctl_load_is_a_refusal_with_what_was_written(roots):
    with pytest.raises(op.Refuse, match="sysctl -p"):
        op.drop(
            [str(roots[0]), "x.conf", "KD-1", "set", "a = 1"],
            load=lambda argv: (255, b"", b"unknown key"),
        )


def test_script_switch(tmp_path):
    flag = str(tmp_path / "script-off")
    assert "выключен" in op.script(["off"], flag) and (tmp_path / "script-off").exists()
    assert "без изменений" in op.script(["off"], flag)
    assert (
        "включён" in op.script(["on"], flag) and not (tmp_path / "script-off").exists()
    )
    assert "без изменений" in op.script(["on"], flag)
    with pytest.raises(op.Refuse):
        op.script(["maybe"], flag)


def _envs_text(envs):
    return json.dumps({"schema_version": 1, "envs": envs}, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


API = {"user": "www-data", "dir": "/var/www/api", "python": "./venv/bin/python", "tools": ["tools/a.py"],
       "probes": "tools/probe_*.py", "read": ["logs"]}


def test_testenvs_writes_the_list_atomically_and_prints_its_sha256(tmp_path):
    path = tmp_path / "test-envs.json"
    path.write_text(_envs_text({"api": dict(API, tools=["tools/old.py"])}))
    text = _envs_text({"api": API})
    said = op.testenvs([text], str(path))
    assert path.read_text() == text and oct(path.stat().st_mode & 0o777) == "0o644"
    assert hashlib.sha256(text.encode()).hexdigest() in said and "окружения: api" in said
    assert sorted(p.name for p in tmp_path.iterdir()) == ["test-envs.json"]  # no draft left


def test_testenvs_of_a_list_with_no_entries_removes_the_file(tmp_path):
    path = tmp_path / "test-envs.json"
    path.write_text(_envs_text({"api": dict(API, read=[])}))
    assert "убран" in op.testenvs([_envs_text({})], str(path)) and not path.exists()
    assert "убран" in op.testenvs([_envs_text({})], str(path))  # none installed: nothing to do


@pytest.mark.parametrize("installed", [None, {"api": dict(API, read=["logs/other"])}, "not json"])
def test_testenvs_refuses_a_list_whose_reads_differ_from_the_installed_one(tmp_path, installed):
    path = tmp_path / "test-envs.json"
    if installed is not None:
        path.write_text(installed if isinstance(installed, str) else _envs_text(installed))
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(op.Refuse, match="deploy_target.sh"):
        op.testenvs([_envs_text({"api": API})], str(path))
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("text", ["[]\n", "{\"schema_version\": 2, \"envs\": {}}\n", "{not json}\n",
                                  _envs_text({}).rstrip("\n")])
def test_testenvs_refuses_what_is_not_a_list_text(tmp_path, text):
    with pytest.raises(op.Refuse):
        op.testenvs([text], str(tmp_path / "test-envs.json"))
    assert not (tmp_path / "test-envs.json").exists()


def test_testenvs_refuses_a_leftover_draft(tmp_path):
    (tmp_path / ".test-envs.json.kd-new").write_text("x")
    with pytest.raises(op.Refuse, match="незаконченная"):
        op.testenvs([_envs_text({"api": dict(API, read=[])})], str(tmp_path / "test-envs.json"))


def test_reboot_writes_the_snapshot_then_reboots(roots):
    calls = []

    def run(argv):
        calls.append(argv)
        if argv[0] == "wg":
            return 127, b"", b"wg: not found"
        return 0, ("out of %s\n" % argv[0]).encode(), b""

    said = op.reboot(["KD-4"], run=run, stamp="20261117T120000Z")
    folder = roots[2] / "kd-4" / "before-reboot-20261117T120000Z"
    assert "перезагрузка запущена" in said and str(folder) in said
    assert (folder / "ss.txt").read_text() == "out of ss\n"
    assert (
        "exit 127" in (folder / "wg.txt").read_text()
    )  # a missing tool does not stop the reboot
    assert calls[-1] == ["systemctl", "reboot"] and len(calls) == len(op.SNAPSHOT) + 1
    with pytest.raises(OSError):  # one snapshot per moment: never over an earlier one
        op.reboot(["KD-4"], run=run, stamp="20261117T120000Z")


def test_a_reboot_that_systemctl_refuses_is_a_refusal(roots):
    def run(argv):
        return (1, b"", b"denied") if argv == ["systemctl", "reboot"] else (0, b"", b"")

    with pytest.raises(op.Refuse, match="systemctl reboot"):
        op.reboot(["KD-4"], run=run, stamp="x")
    with pytest.raises(op.Refuse):
        op.reboot([], run=run)


DAY = 86400
NOW = 2_000_000_000


def _age(path, days, now=NOW):
    os.utime(str(path), (now - days * DAY, now - days * DAY), follow_symlinks=False)


def _copy(root, name, days, inner_days=None, now=NOW):
    """/root/<name>/crontab.before, everything <days> old; <inner_days> — the file's own age."""
    folder = root / name
    folder.mkdir()
    (folder / "crontab.before").write_text("x\n")
    _age(folder / "crontab.before", days if inner_days is None else inner_days, now)
    _age(folder, days, now)
    return folder


def test_prune_removes_the_copies_older_than_30_days_and_keeps_newer(roots):
    root = roots[2]
    old = _copy(root, "kd-7", 31)
    fresh = _copy(root, "kd-8", 29)
    # an old directory with one newer change inside: its newest change counts
    touched = _copy(root, "kd-9", 40, inner_days=2)
    nested = _copy(root, "kd-10", 45)
    (nested / "before-reboot-x").mkdir()
    (nested / "before-reboot-x" / "ss.txt").write_text("y")
    _age(nested / "before-reboot-x" / "ss.txt", 1)
    _age(nested / "before-reboot-x", 45)
    _age(nested, 45)
    done, failed = op.prune([], now=NOW)
    assert failed == [] and not old.exists()
    assert fresh.exists() and touched.exists() and nested.exists()
    assert done == ["%s: удалён, последнее изменение 2033-04-17" % old]


def test_prune_touches_only_real_kd_directories_and_never_follows_a_link(roots, tmp_path):
    root = roots[2]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    _age(outside / "keep", 90)
    _age(outside, 90)
    (root / "kd-1").symlink_to(outside)  # a link with a card's name
    (root / "kd-2").write_text("a file")
    _age(root / "kd-2", 90)
    for name in ("kd9503", "kd-12x", ".ssh", "KD-3", "kd-"):
        _copy(root, name, 90)
    inner = _copy(root, "kd-4", 90)
    (inner / "link").symlink_to(outside / "keep")  # a link inside a removed copy: only the link goes
    _age(inner / "link", 90)
    _age(inner, 90)
    done, failed = op.prune([], now=NOW)
    assert failed == [] and len(done) == 1 and not inner.exists()
    assert (outside / "keep").read_text() == "keep"
    assert (root / "kd-1").is_symlink() and (root / "kd-2").read_text() == "a file"
    for name in ("kd9503", "kd-12x", ".ssh", "KD-3", "kd-"):
        assert (root / name / "crontab.before").exists(), name


def test_prune_goes_on_after_a_directory_it_cannot_remove_and_main_exits_1(
    roots, monkeypatch
):
    root = roots[2]
    for name in ("kd-1", "kd-2", "kd-3"):
        _copy(root, name, 60)
    real = op.shutil.rmtree

    def remove(path):
        if path.endswith("kd-2"):
            raise PermissionError(13, "Permission denied")
        real(path)

    done, failed = op.prune([], now=NOW, remove=remove)
    assert len(done) == 2 and len(failed) == 1 and "kd-2" in failed[0]
    assert not (root / "kd-1").exists() and not (root / "kd-3").exists()
    assert (root / "kd-2").exists()
    # main runs on the clock: the same two copies, old by today
    monkeypatch.setattr(op.shutil, "rmtree", remove)
    real(str(root / "kd-2"))
    _copy(root, "kd-2", 60, now=time.time())
    _copy(root, "kd-5", 60, now=time.time())
    out, err = io.StringIO(), io.StringIO()
    assert op.main(["prune"], out, err) == 1
    assert "kd-2: не удалён" in err.getvalue() and "kd-5: удалён" in out.getvalue()
    assert "удалено 1, не удалось 1" in out.getvalue()


def test_prune_takes_no_arguments_and_reports_an_empty_run(roots):
    with pytest.raises(op.Refuse):
        op.prune(["/root"])
    out, err = io.StringIO(), io.StringIO()
    assert op.main(["prune"], out, err) == 0
    assert out.getvalue() == "prune: удалено 0, не удалось 0 (срок 30 дней)\n"


def test_prune_is_no_step_of_a_plan():
    """The timer runs prune; neither the stage's catalog nor a server's gate forms a plan step of it."""
    from kd import admin_operations

    from gate import agent_exec_gate as gate

    verbs = admin_operations.VERBS + admin_operations.TYPED_VERBS + admin_operations.APP_VERBS
    assert not [verb for verb in verbs if "prune" in verb]
    for module in (admin_operations, gate):  # the helper's words are formed only for its plan verbs
        assert '"prune"' not in Path(module.__file__).read_text(encoding="utf-8")
    for verb in ("cron.line", "file.drop", "gate.script"):
        with pytest.raises(gate.Deny):
            gate.typed_argv(verb, {"value": "prune", "mark": "prune", "action": "prune"})


def test_main_reports_a_refusal_with_exit_2():
    out, err = io.StringIO(), io.StringIO()
    assert op.main(["reboot"], out, err) == 2 and "agent-typed-op" in err.getvalue()


def test_the_instructions_example_keeps_its_copy_in_the_cards_directory_and_passes_the_rules():
    """The sysadmin's example plan copies into /root/kd-<n>/, which prune cleans, and the stage takes it."""
    from kd import exec_policy

    from sysadmin import denylist

    role = (Path(op.__file__).resolve().parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
    example = role.split('"script": "set -e', 1)[1].split('", "what"', 1)[0]
    script = json.loads('"set -e%s"' % example)
    assert "cp /etc/nginx/nginx.conf /root/kd-<n>/\n" in script and "/root/nginx" not in role
    script = script.replace("<n>", "9531")
    assert exec_policy.protect(script) is None and exec_policy.classify(script) is None
    assert denylist.check(script, "node-a") is None
    assert op.COPY_DIR.match("kd-9531")
