"""The read profile (`agent-ro-gate --read`, the read key of kd-server-read): the full profile without the login
history and the server's protection scheme — those stay with the sysadmin's key."""

import io
import posixpath
import sys

import pytest

from gate import agent_ro_gate as gate

OPEN = [
    "uptime",
    "df -h",
    "free -m",
    "ps aux",
    "tail -n 100 /var/log/nginx/error.log",
    "tail -n 100 /var/log/app/api.log",
    "cat /etc/nginx/nginx.conf",
    "cat /etc/crontab",
    "cat /etc/hosts",
    "ls -la /var/log",
    "ls -la /etc",
    "cat /var/www/app.example.test/docs/18_infrastructure_map.md",
    "cat /opt/app/docs/server.md",
    "grep -i error /var/log/app/api.log",
    "find /var/log -maxdepth 2 -name *.gz -mtime +7",
    "du -sh /var/log",
    "stat /backups/db.sql.gz",
    "conf /var/www/app/.env",
    "crontab -l",
    "ip addr show",
    "cat /proc/meminfo",
    "cat /var/log/kern.log",
    "cat /var/log/dpkg.log",
    "cat /var/log/securex.log",
    "cat /etc/sshguard.conf",
]

ROOT_OPEN = [
    "crontab -l -u root",
    "docker ps",
    "docker ps -a",
    "ss -tlnpu",
    "du -sh /var/lib/mysql",
    "du -h --max-depth=1 /var/lib/mysql",
    "dmesg -T",
    "dmesg -T --level=err,warn",
    "certbot certificates",
    "needrestart -b -r l",
    "dnf -q -C check-update --security",
    "dnf needs-restarting -r",
    "find /root -maxdepth 3 -regex /root/kd-.+ -ls",
    "find /tmp -maxdepth 2 -ls",
]

# Root's home beyond the step copies and every other listing of /root and /tmp (KD-9533): only the two exact forms
# run as root, whatever the profile.
ROOT_HOME_CLOSED = [
    "cat /root/.ssh/authorized_keys",
    "ls /root",
    "ls -la /root",
    "ls -la /root/.ssh",
    "ls -la /root/kd-9531",
    "cat /root/kd-9531/crontab.before",
    "stat /root/kd-9531",
    "find /root -maxdepth 3 -ls",
    "find /root -maxdepth 1",
    "find /root/.ssh -maxdepth 1 -ls",
    "find /root/kd-9531 -maxdepth 2 -ls",
    "find /root -maxdepth 4 -regex /root/kd-.+ -ls",
    "find /root -maxdepth 3 -regex /root/.+ -ls",
    "find /root -maxdepth 3 -regex /root/kd-.+ -ls -o -name authorized_keys",
    "find /root -maxdepth 3 -regex /root/kd-.+ -printf %p",
    "find /tmp -maxdepth 3 -ls",
    "find /tmp -maxdepth 2",
    "find /tmp -maxdepth 2 -ls -newer /root/.ssh/authorized_keys",
    "find /tmp/kd-evidence -maxdepth 1 -ls",
    "ls -la /tmp",
    "cat /tmp/x",
    "du -sh /root",
]

CLOSED_COMMANDS = [
    "last",
    "last -n 5",
    "who",
    "who -a",
    "mysql -e 'select 1'",
    "mysql -D app -e 'select 1'",
]

ROOT_CLOSED = [
    "wg show",
    "wg show all endpoints",
    "iptables -S",
    "iptables -t nat -L -n -v",
    "ip6tables -S",
    "nft list ruleset",
    "ufw status verbose",
    "fail2ban-client status sshd",
    "ls -la /etc/sudoers.d",
    "ssh-keygen -lf /root/.ssh/authorized_keys",
    "agent-sec-snapshot",
    "agent-hindsight-usage",
]

CLOSED_PATHS = [
    "cat /var/log/auth.log",
    "tail -n 5 /var/log/auth.log.1",
    "grep sshd /var/log/auth.log",
    "cat /var/log/secure",
    "cat /var/log/secure-20261101",
    "stat /var/log/wtmp",
    "ls -la /var/log/btmp",
    "ls -la /var/log/btmp.1",
    "cat /var/log/lastlog",
    "cat /var/log/faillog",
    "cat /var/log/tallylog",
    "ls /var/log/audit",
    "cat /var/log/audit/audit.log",
    "find /var/log/audit -maxdepth 1",
    "cat /var/log/fail2ban.log",
    "cat /var/log/fail2ban.log.1",
    "cat /var/log/ufw.log",
    "ls /var/log/journal",
    "du -sh /var/log/journal",
    "cat /var/log/syslog",
    "cat /var/log/syslog.1",
    "cat /var/log/messages",
    "cat /var/log/messages-20261101",
    # rsyslog's daemon facility: systemd's own "Started Session 42 of user root."
    "cat /var/log/daemon.log",
    "grep -e Session /var/log/daemon.log.1",
    # cloud-init prints the table of root's authorized keys (fingerprints, comments)
    "cat /var/log/cloud-init.log",
    "cat /var/log/cloud-init-output.log",
    "cat /var/log/sudo.log",
    "ls /var/log/sudo-io",
    "cat /var/log/openvpn/status.log",
    "cat /var/log/firewalld",
    "cat /etc/ssh/sshd_config",
    "ls /etc/ssh",
    "cat /etc/ssh/sshd_config.d/10-hardening.conf",
    "cat /etc/sudoers",
    "ls /etc/sudoers.d",
    "cat /etc/sudoers.d/agent-ro",
    "ls /etc/ufw",
    "cat /etc/ufw/user.rules",
    "cat /etc/iptables/rules.v4",
    "cat /etc/iptables.up.rules",
    "cat /etc/iptables.rules",
    "cat /etc/ip6tables.up.rules",
    "cat /etc/nftables.conf",
    "ls /etc/nftables.d",
    "cat /etc/sysconfig/iptables",
    "cat /etc/sysconfig/ip6tables",
    "cat /etc/sysconfig/nftables.conf",
    "ls /etc/firewalld",
    "ls /etc/fail2ban",
    "cat /etc/fail2ban/jail.local",
    "ls -la /etc/wireguard",
    "ls /etc/openvpn",
    "cat /etc/hosts.allow",
    "cat /etc/hosts.deny",
    "cat /etc/pam.d/sshd",
    "cat /etc/security/access.conf",
    "cat /etc/agent-ro-gate/forbidden.json",
    "ls /etc/agent-ro-gate",
    "cat /etc/agent-exec-gate/test-envs.json",
    # the platform's own trees: on the factory host the gate is not a second door to them
    "ls /etc/digipaddock",
    "cat /etc/digipaddock/host.json",
    "cat /var/log/digipaddock/cabinet.log",
    "tail -n 5 /var/log/digipaddock-data/data.jsonl",
    "cat /etc/hindsight/env",
    # the memory server's database: its log carries a failed statement whole, its pg_hba the access rules
    "cat /var/log/postgresql/postgresql-18-main.log",
    "ls /var/log/postgresql",
    "cat /etc/postgresql/18/main/pg_hba.conf",
    "ls /opt/digipaddock",
    "cat /opt/digipaddock/agents/sysadmin/inventory.json",
    "cat /etc/claude-code/managed-settings.json",
    "conf /opt/digipaddock/.env",
]

FULL_ONLY = [
    "last -n 5",
    "who",
    "wg show",
    "iptables -S",
    "ls -la /etc/sudoers.d",
    "cat /var/log/auth.log",
    "cat /var/log/syslog",
    "cat /etc/ssh/sshd_config",
    "ls -la /etc/wireguard",
    "cat /etc/digipaddock/host.json",
]


@pytest.mark.parametrize("raw", OPEN)
def test_what_a_reader_needs_is_open(raw):
    assert gate.check_read(raw) == gate.check(raw)
    assert gate.check_read(raw).sudo is False


@pytest.mark.parametrize("raw", ROOT_OPEN)
def test_root_forms_about_the_servers_state_are_open(raw):
    assert gate.check_read(raw) == gate.Plan(raw.split(), True)


def test_every_root_form_is_either_listed_as_open_or_closed():
    assert gate.READ_SUDO <= set(gate.SUDO_EXACT)
    for form in set(gate.SUDO_EXACT) - gate.READ_SUDO:
        with pytest.raises(gate.Deny, match="сисадмин"):
            gate.check_read(" ".join(form))


@pytest.mark.parametrize("raw", [f"du -sh -x {d}" for d in ("/", "/home", "/srv", "/var", "/var/lib", "/tmp", "/root")]
                         + [f"du -h --max-depth=2 -x {d}" for d in ("/", "/home", "/srv", "/var", "/var/lib", "/tmp", "/root")])
def test_the_disk_by_directories_is_the_sysadmins_alone(raw):
    """KD-9625: the full profile runs these as root; the read profile refuses every one."""
    assert gate.check(raw).sudo is True
    with pytest.raises(gate.Deny, match="сисадмин"):
        gate.check_read(raw)


@pytest.mark.parametrize("raw", ROOT_HOME_CLOSED)
def test_root_home_and_tmp_open_only_as_the_two_listings(raw):
    for check in (gate.check_read, gate.check):
        with pytest.raises(gate.Deny):
            check(raw)


@pytest.mark.parametrize("raw", CLOSED_COMMANDS + ROOT_CLOSED + CLOSED_PATHS)
def test_the_login_history_and_the_protection_scheme_are_closed(raw):
    with pytest.raises(gate.Deny):
        gate.check_read(raw)


@pytest.mark.parametrize(
    "raw", ["last", "wg show", "cat /var/log/auth.log", "ls /etc/ssh"]
)
def test_a_refusal_says_who_reads_it(raw):
    with pytest.raises(gate.Deny, match="сисадмин"):
        gate.check_read(raw)


def test_mysql_refusal_names_the_data_command():
    with pytest.raises(gate.Deny, match="kd-data"):
        gate.check_read("mysql -e 'select 1'")


@pytest.mark.parametrize("raw", FULL_ONLY)
def test_the_full_profile_is_unchanged(raw):
    assert gate.check(raw)


def test_the_profile_does_not_outlive_the_check():
    gate.check_read("uptime")
    assert gate.check("cat /var/log/auth.log")
    with pytest.raises(gate.Deny):
        gate.check_read("cat /var/log/auth.log")
    assert gate.check("cat /var/log/auth.log")


def test_a_symlink_into_the_login_history_is_closed(monkeypatch):
    links = {"/var/www/site/link": "/var/log/auth.log"}
    monkeypatch.setattr(gate, "realpath", lambda p: links.get(p, posixpath.normpath(p)))
    assert gate.check("cat /var/www/site/link")
    with pytest.raises(gate.Deny, match="сисадмин"):
        gate.check_read("cat /var/www/site/link")


def test_the_general_secret_paths_stay_closed_in_the_read_profile():
    for raw in (
        "cat /etc/shadow",
        "cat /var/www/site/.env",
        "cat /root/.ssh/id_rsa",
        "cat /tmp/x",
    ):
        with pytest.raises(gate.Deny):
            gate.check_read(raw)


def serve(monkeypatch, argv, raw):
    logged, ran = [], []
    monkeypatch.setattr(gate, "_log", logged.append)
    monkeypatch.setattr(
        gate, "materialize", lambda plan: ["/usr/bin/" + plan.argv[0]] + plan.argv[1:]
    )
    monkeypatch.setattr(
        gate,
        "run_limited",
        lambda command, **kw: (
            ran.append(command) or gate.Result(0, b"ok\n", False, False)
        ),
    )
    out, err = io.BytesIO(), io.BytesIO()
    code = gate.main(argv, {"SSH_ORIGINAL_COMMAND": raw}, out, err)
    return code, out.getvalue(), err.getvalue().decode("utf-8"), logged, ran


def test_main_read_refuses_and_logs_with_its_tag(monkeypatch):
    code, out, err, logged, ran = serve(
        monkeypatch, ["--read"], "cat /var/log/auth.log"
    )
    assert (code, out, ran) == (126, b"", [])
    assert "сисадмин" in err
    assert logged and logged[0].startswith("read deny (")
    assert gate.check("cat /var/log/auth.log")  # the profile ended with the call


def test_main_read_runs_an_open_command(monkeypatch):
    code, out, err, logged, ran = serve(monkeypatch, ["--read"], "uptime")
    assert (code, out, err) == (0, b"ok\n", "")
    assert logged == ["read allow: uptime"]
    assert ran == [["/usr/bin/uptime"]]


def test_main_without_a_mode_is_the_full_profile(monkeypatch):
    code, out, err, logged, ran = serve(monkeypatch, [], "cat /var/log/auth.log")
    assert code == 0 and logged == ["allow: cat /var/log/auth.log"]


def test_main_names_its_modes(monkeypatch):
    code, out, err, logged, ran = serve(monkeypatch, ["--reed"], "uptime")
    assert code == 2 and "--read" in err and ran == []
    code, out, err, logged, ran = serve(monkeypatch, ["--read", "--data"], "uptime")
    assert code == 2 and ran == []


# --- a service's journal: by its unit only, without the records of logins and sudo --------------------------

SHORT_ISO = ["-o", "short-iso"]
JOURNAL_OPEN = [
    ("journalctl -u nginx -n 50 --no-pager", ["-u", "nginx", "-n", "50", "--no-pager"]),
    (
        "journalctl --unit=php8.3-fpm.service --since yesterday -p err -r",
        ["--unit=php8.3-fpm.service", "--since", "yesterday", "-p", "err", "-r"],
    ),
    (
        "journalctl -u app@blue -u app-worker.timer -b -1 -q --utc -a -l",
        [
            "-u",
            "app@blue",
            "-u",
            "app-worker.timer",
            "-b",
            "-1",
            "-q",
            "--utc",
            "-a",
            "-l",
        ],
    ),
    (
        'journalctl -u nginx -g "timeout|refused" --case-sensitive=false -n 20 -e',
        [
            "-u",
            "nginx",
            "-g",
            "timeout|refused",
            "--case-sensitive=false",
            "-n",
            "20",
            "-e",
        ],
    ),
    ("journalctl -u cron -S today -U now", ["-u", "cron", "-S", "today", "-U", "now"]),
]
JOURNAL_CLOSED = [
    "journalctl",
    "journalctl -n 50",
    "journalctl -b",
    "journalctl -k",
    "journalctl --dmesg -u nginx",
    "journalctl -u ssh",
    "journalctl -u sshd.service",
    "journalctl -u sshd@1.service",
    "journalctl -u ssh.socket",
    "journalctl -u systemd-logind",
    "journalctl -u fail2ban",
    "journalctl -u ufw.service",
    "journalctl -u firewalld",
    "journalctl -u nftables",
    "journalctl -u wg-quick@wg0",
    "journalctl -u openvpn-server@srv",
    "journalctl -u user@1000",
    "journalctl -u getty@tty1",
    "journalctl -u auditd",
    "journalctl -u digipaddock-cabinet",
    "journalctl -u hindsight-api.service",
    "journalctl -u nginx -u ssh",
    "journalctl -u nginx --unit=sshd",
    "journalctl -u s*",
    'journalctl -u "ss[h]"',
    'journalctl -u "ss?"',
    "journalctl -u session-1.scope",
    "journalctl -u user.slice",
    "journalctl --user-unit app",
    "journalctl -u nginx -t sudo",
    "journalctl -u nginx --identifier=sudo",
    "journalctl -u nginx -F MESSAGE",
    "journalctl -u nginx -o cat",
    "journalctl -u nginx -o short-iso",
    "journalctl -u nginx --output-fields=MESSAGE",
    "journalctl -u nginx --no-hostname",
    "journalctl -u nginx _COMM=sudo",
    "journalctl -u nginx + _PID=1",
    "journalctl -u nginx /usr/sbin/sshd",
    "journalctl -u nginx -- 5",
    "journalctl -u nginx 5",
    "journalctl -u nginx -m",
    "journalctl -u nginx -x",
    "journalctl -xu cron -S today -U now",
    "journalctl -u nginx --show-cursor",
    "journalctl -u nginx -c x",
    "journalctl -u nginx --list-boots",
    "journalctl -u nginx -N",
    "journalctl -u nginx --disk-usage",
    "journalctl -u nginx --system",
    "journalctl -u nginx --exclude-identifier=nginx",
]


@pytest.mark.parametrize("raw,words", JOURNAL_OPEN)
def test_a_units_journal_is_open_in_one_output_format(raw, words):
    assert gate.check_read(raw) == gate.Plan(["journalctl"] + words + SHORT_ISO, False)


@pytest.mark.parametrize("raw", JOURNAL_CLOSED)
def test_the_journal_is_closed_without_a_unit_and_for_the_guards_units(raw):
    with pytest.raises(gate.Deny):
        gate.check_read(raw)


def test_a_journal_refusal_names_the_form():
    with pytest.raises(gate.Deny, match="journalctl -u <юнит>"):
        gate.check_read("journalctl -n 50")
    with pytest.raises(gate.Deny, match="сисадмин"):
        gate.check_read("journalctl -u ssh")


def test_the_full_profiles_journal_is_unchanged():
    for raw in (
        "journalctl -n 50",
        "journalctl -u ssh -o cat",
        "journalctl -t sudo",
        "journalctl -u nginx",
    ):
        assert gate.check(raw) == gate.Plan(raw.split(), False)


JOURNAL = (
    b"-- Boot 6a5f0c0d5e5b4e0c8a0f3a2b1c0d9e8f --\n"
    b"2026-12-01T10:00:00+0400 web1 nginx[10]: worker started\n"
    b"2026-12-01T10:00:01+0400 web1 sudo[11]:     root : TTY=pts/0 ; USER=root ; COMMAND=/usr/bin/id\n"
    b"                                          a second line of the sudo record\n"
    b"2026-12-01T10:00:02+0400 web1 sshd[12]: Accepted publickey for root from 203.0.113.10 port 5\n"
    b"2026-12-01T10:00:03+0400 web1 app[13]: line one\n"
    b"    continued\n"
    b"2026-12-01T10:00:04+0400 web1 /usr/sbin/sshd[14]: by its path\n"
    b"2026-12-01T10:00:05+0400 web1 systemd-logind[15]: New session 5 of user root.\n"
    b"2026-12-01T10:00:06+0400 web1 SUDO: in capitals\n"
    b"2026-12-01T10:00:07+0400 web1 su: (to app) root on none\n"
    b"2026-12-01T10:00:08+0400 web1 sudoers-audit[16]: a name that only starts alike\n"
    b"Hint: You are currently not seeing messages from other users and the system.\n"
)
PUBLIC = (
    b"-- Boot 6a5f0c0d5e5b4e0c8a0f3a2b1c0d9e8f --\n"
    b"2026-12-01T10:00:00+0400 web1 nginx[10]: worker started\n"
    b"2026-12-01T10:00:03+0400 web1 app[13]: line one\n"
    b"    continued\n"
    b"2026-12-01T10:00:08+0400 web1 sudoers-audit[16]: a name that only starts alike\n"
    b"Hint: You are currently not seeing messages from other users and the system.\n"
)


def test_records_of_logins_and_sudo_leave_a_units_journal():
    assert gate.drop_private(JOURNAL) == PUBLIC
    assert gate.drop_private(b"") == b""
    assert gate.drop_private(PUBLIC) == PUBLIC


def test_main_read_drops_those_records_and_the_full_profile_keeps_them(monkeypatch):
    monkeypatch.setattr(gate, "_log", lambda message: None)
    monkeypatch.setattr(
        gate, "materialize", lambda plan: ["/usr/bin/journalctl"] + plan.argv[1:]
    )
    ran = []
    monkeypatch.setattr(
        gate,
        "run_limited",
        lambda command, **kw: (
            ran.append(command) or gate.Result(0, JOURNAL, False, False)
        ),
    )
    for argv, expected in ((["--read"], PUBLIC), ([], JOURNAL)):
        out = io.BytesIO()
        assert (
            gate.main(
                argv,
                {"SSH_ORIGINAL_COMMAND": "journalctl -u nginx -n 20"},
                out,
                io.BytesIO(),
            )
            == 0
        )
        assert out.getvalue() == expected
    assert ran == [
        ["/usr/bin/journalctl", "-u", "nginx", "-n", "20", "-o", "short-iso"],
        ["/usr/bin/journalctl", "-u", "nginx", "-n", "20"],
    ]


def _prints(text):
    return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(%r)" % (text,)]


def test_a_journal_search_does_not_count_or_return_those_records():
    lines = [
        b"2026-12-01T10:00:05+0400 web1 app[1]: request five\n",
        b"2026-12-01T10:00:04+0400 web1 sudo[2]: request by sudo\n",
        b"2026-12-01T10:00:03+0400 web1 app[1]: request three\n",
        b"2026-12-01T10:00:02+0400 web1 app[1]: request two\n",
    ]
    result = gate.run_journal_grep(
        _prints(b"".join(lines)), 2, True, timeout=30, skip=gate.private_entry
    )
    assert result.output == lines[2] + lines[0]
    only = gate.run_journal_grep(
        _prints(lines[1]), 2, True, timeout=30, skip=gate.private_entry
    )
    assert only == gate.Result(1, b"", False, False)


def test_main_read_gives_the_search_its_filter(monkeypatch):
    monkeypatch.setattr(gate, "_log", lambda message: None)
    monkeypatch.setattr(
        gate, "materialize", lambda plan: ["/usr/bin/journalctl"] + plan.argv[1:]
    )
    seen = []
    monkeypatch.setattr(
        gate,
        "run_journal_grep",
        lambda command, count, flip, **kw: (
            seen.append((command, kw.get("skip"))) or gate.Result(1, b"", False, False)
        ),
    )
    for argv in (["--read"], []):
        gate.main(
            argv,
            {"SSH_ORIGINAL_COMMAND": "journalctl -u nginx -g x"},
            io.BytesIO(),
            io.BytesIO(),
        )
    assert seen[0] == (
        ["/usr/bin/journalctl", "-u", "nginx", "-g", "x", "-o", "short-iso", "-q"],
        gate.private_entry,
    )
    assert seen[1] == (["/usr/bin/journalctl", "-u", "nginx", "-g", "x", "-q"], None)


# --- systemctl status: the state without the journal's lines ------------------------------------------------


@pytest.mark.parametrize(
    "raw,words",
    [
        ("systemctl status nginx", ["--lines=0", "status", "nginx"]),
        (
            "systemctl status nginx --no-pager -l",
            ["--lines=0", "status", "nginx", "--no-pager", "-l"],
        ),
        ("systemctl status", ["--lines=0", "status"]),
        ("systemctl is-active nginx", ["is-active", "nginx"]),
        ("systemctl show -p ActiveState nginx", ["show", "-p", "ActiveState", "nginx"]),
        ("systemctl list-units --failed", ["list-units", "--failed"]),
        ("systemctl cat nginx", ["cat", "nginx"]),
    ],
)
def test_systemctl_status_comes_without_journal_lines(raw, words):
    assert gate.check_read(raw) == gate.Plan(["systemctl"] + words, False)


@pytest.mark.parametrize(
    "raw",
    [
        "systemctl status nginx -n 50",
        "systemctl status nginx --lines=50",
        "systemctl status -n5 nginx",
    ],
)
def test_systemctl_status_cannot_ask_for_journal_lines(raw):
    with pytest.raises(gate.Deny, match="journalctl -u"):
        gate.check_read(raw)
    assert gate.check(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "systemctl status -- ssh",
        "systemctl status -- nginx",
        "systemctl -- status nginx",
        "systemctl status nginx -- --lines=5",
    ],
)
def test_systemctl_status_takes_no_double_dash(raw):
    """After `--` every word is a unit to systemctl: the gate's own --lines=0 became one, and the last journal
    lines of ssh.service were printed (the review of KD-9509)."""
    with pytest.raises(gate.Deny, match="--"):
        gate.check_read(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "systemctl status ssh",
        "systemctl status sshd.service",
        "systemctl status nginx ssh",
        "systemctl status systemd-logind",
        "systemctl status user@0.service",
        "systemctl status fail2ban",
        "systemctl status wg-quick@wg0",
        "systemctl status digipaddock-cabinet",
        "systemctl status ss*",
        "systemctl status session-4.scope",
    ],
)
def test_systemctl_status_of_a_guards_unit_is_closed(raw):
    """The second layer under --lines=0: the status of a unit whose journal is closed is closed too, and a pattern
    cannot be checked against that list."""
    with pytest.raises(gate.Deny):
        gate.check_read(raw)
    assert gate.check(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "systemctl is-active ssh",
        "systemctl show -p ActiveState ssh",
        "systemctl cat nginx",
        "systemctl list-units ss*",
    ],
)
def test_the_other_systemctl_verbs_carry_no_journal_and_stay_open(raw):
    assert gate.check_read(raw)


# --- a SQLite file is read by a query, never as bytes -----------------------------------------------------------


def test_a_sqlite_file_its_wal_and_its_journal_are_told_by_their_first_bytes(tmp_path):
    import sqlite3

    db = tmp_path / "app.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE users (login TEXT, password TEXT)")
    conn.commit()
    conn.close()
    wal = tmp_path / "app.db-wal"
    wal.write_bytes(bytes.fromhex("377f0682") + b"\0" * 28)
    wal_le = tmp_path / "old.db-wal"
    wal_le.write_bytes(bytes.fromhex("377f0683") + b"\0" * 28)
    journal = tmp_path / "app.db-journal"
    journal.write_bytes(bytes.fromhex("d9d505f920a163d7") + b"\0" * 20)
    text = tmp_path / "app.log"
    text.write_bytes(b"SQLite format 3 is what the manual calls it\n")
    assert all(gate.is_sqlite_file(str(path)) for path in (db, wal, wal_le, journal))
    assert not gate.is_sqlite_file(str(text))
    assert not gate.is_sqlite_file(str(tmp_path))  # a directory
    assert not gate.is_sqlite_file(str(tmp_path / "missing"))


@pytest.mark.parametrize(
    "raw",
    [
        "cat /var/www/app/writable/app.db",
        "head -n 5 /var/www/app/writable/app.db",
        "tail -n 5 /var/www/app/writable/app.db",
        "grep -a -e admin /var/www/app/writable/app.db",
        "grep -c -e x /var/log/app/api.log /var/www/app/writable/app.db",
    ],
)
def test_the_read_profile_never_prints_a_sqlite_file_as_bytes(monkeypatch, raw):
    """`cat` of the database prints the cells the query form reads as NULL (the review of KD-9509)."""
    monkeypatch.setattr(gate, "is_sqlite_file", lambda path: path.endswith("app.db"))
    monkeypatch.setattr(gate, "_holds_private_key", lambda path, deadline: False)
    with pytest.raises(gate.Deny, match="sqlite3 /var/www/app/writable/app.db"):
        gate.check_read(raw)
    assert gate.check(raw)  # the sysadmin's key reads every column by a query anyway


def test_listing_and_querying_a_sqlite_file_stay_open(monkeypatch):
    monkeypatch.setattr(gate, "is_sqlite_file", lambda path: True)
    for raw in (
        "ls -la /var/www/app/writable/app.db",
        "stat /var/www/app/writable/app.db",
        "du -sh /var/www/app/writable/app.db",
        'sqlite3 /var/www/app/writable/app.db "SELECT name FROM sqlite_master"',
    ):
        assert gate.check_read(raw)
