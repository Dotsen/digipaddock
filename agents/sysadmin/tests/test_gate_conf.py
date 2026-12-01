"""`conf <path>`: an application's config.ini / .env through agent-conf-view — names shown, values hidden."""

import io
import re

import pytest

from gate import agent_ro_gate as gate

HEX = "a" * 64


def which(name, path=None):
    return name if name.startswith("/") else "/usr/bin/" + name


@pytest.mark.parametrize(
    "path",
    [
        "/var/www/app/.env",
        "/var/www/api.example.test/config.ini",
        "/var/www/app/config.ini.bak",
        "/var/www/app/.env.production",
        "/opt/app/daemon-shop.env",
        "/etc/proxyd.env",
    ],
)
def test_conf_takes_a_config_file(path):
    assert gate.check("conf " + path) == gate.Plan(["conf", path], False)


@pytest.mark.parametrize(
    "raw",
    [
        "conf",
        "conf /var/www/app/.env /var/www/app/config.ini",
        "conf -n /var/www/app/.env",
        "conf --help",
        "conf /etc/shadow",
        "conf /etc/nginx/nginx.conf",
        "conf /var/www/app/settings.php",
        "conf /var/www/app/id_ed25519",
        "conf /var/www/app/.git/config",
        "conf /var/www/app/vpn/client.conf",
        "conf /etc/wireguard/wg0.env",
        "conf /root/.env",
        "conf /home/app/.env",
        "conf /tmp/.env",
        "conf /backups/.env",
        "conf var/www/app/.env",
        "conf /var/www/app/../other/.env",
    ],
)
def test_conf_refuses_everything_else(raw):
    with pytest.raises(gate.Deny):
        gate.check(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "cat /var/www/app/.env",
        "head -n 5 /var/www/app/config.ini",
        "grep PORT /opt/app/daemon-shop.env",
    ],
)
def test_reading_the_file_itself_is_still_refused_and_names_conf(raw):
    with pytest.raises(
        gate.Deny, match="путь запрещён.*conf " + re.escape(raw.split()[-1])
    ):
        gate.check(raw)


def test_a_path_refused_for_another_reason_does_not_name_conf():
    with pytest.raises(gate.Deny) as refusal:
        gate.check("cat /var/www/app/id_ed25519")
    assert "conf" not in str(refusal.value)


def test_conf_refuses_a_symlink_that_leaves_the_family(monkeypatch):
    monkeypatch.setattr(gate, "realpath", lambda p: "/var/www/app/app_keys.json")
    with pytest.raises(gate.Deny, match="config.ini"):
        gate.check("conf /var/www/app/.env")


def test_conf_refuses_a_symlink_to_a_forbidden_path(monkeypatch):
    monkeypatch.setattr(gate, "realpath", lambda p: "/root/app/.env")
    with pytest.raises(gate.Deny, match="путь запрещён"):
        gate.check("conf /var/www/app/.env")


def test_conf_follows_a_symlink_inside_the_family(monkeypatch):
    monkeypatch.setattr(gate, "realpath", lambda p: "/opt/shared/config.ini")
    assert gate.check("conf /var/www/app/.env").argv == ["conf", "/var/www/app/.env"]


def test_the_deployments_own_forbidden_paths_apply_to_conf(monkeypatch):
    monkeypatch.setattr(gate, "_extra", (re.compile(r"/billing/"),))
    with pytest.raises(gate.Deny, match="путь запрещён"):
        gate.check("conf /var/www/billing/.env")
    assert gate.check("conf /var/www/shop/.env")


def test_materialize_gives_the_helper_by_its_absolute_path():
    plan = gate.check("conf /var/www/app/.env")
    assert gate.materialize(plan, which) == [gate.CONF_VIEW, "/var/www/app/.env"]
    with pytest.raises(gate.Deny, match="нет команды: conf"):
        gate.materialize(plan, lambda name, path=None: None)


def test_run_conf_gives_the_path_on_stdin_and_reads_as_root_only_after_13():
    calls = []

    def runner(argv, env=None, feed=None):
        calls.append((argv, b"".join(feed), env))
        if len(calls) == 1:
            return gate.Result(13, b"agent-conf-view: no permission\n", False, False)
        return gate.Result(0, b"PORT=8080\n", False, False)

    result = gate.run_conf(
        [gate.CONF_VIEW, "/var/www/app/.env"], which=which, runner=runner
    )
    assert result == gate.Result(0, b"PORT=8080\n", False, False)
    assert calls == [
        ([gate.CONF_VIEW], b"/var/www/app/.env\n", gate.CHILD_ENV),
        (
            ["/usr/bin/sudo", "-n", gate.CONF_VIEW],
            b"/var/www/app/.env\n",
            gate.CHILD_ENV,
        ),
    ]


@pytest.mark.parametrize("code", [0, 1, 2])
def test_run_conf_does_not_go_to_root_for_another_code(code):
    calls = []

    def runner(argv, env=None, feed=None):
        calls.append(argv)
        return gate.Result(code, b"x\n", False, False)

    assert (
        gate.run_conf(
            [gate.CONF_VIEW, "/var/www/app/.env"], which=which, runner=runner
        ).returncode
        == code
    )
    assert calls == [[gate.CONF_VIEW]]


def test_sudoers_has_the_helper_by_digest_and_without_arguments():
    lines = gate.sudoers_lines(which, digest=lambda path: HEX)
    assert (
        'agent-ro ALL=(root) NOPASSWD: sha256:%s /usr/local/bin/agent-conf-view ""'
        % HEX
        in lines
    )
    assert not any("*" in line for line in lines)


def test_sudoers_has_no_helper_line_without_the_file_or_its_digest():
    absent = gate.sudoers_lines(
        lambda name, path=None: None if "conf-view" in name else which(name),
        digest=lambda p: HEX,
    )
    unread = gate.sudoers_lines(
        which, digest=lambda path: None if "conf-view" in path else HEX
    )
    for lines in (absent, unread):
        assert not any("agent-conf-view" in line for line in lines)
        assert any("agent-sec-snapshot" in line for line in lines)


def test_conf_is_not_a_root_form_of_its_own():
    assert ("agent-conf-view",) not in gate.SUDO_EXACT
    with pytest.raises(gate.Deny):
        gate.check("agent-conf-view")


def test_main_prints_the_view_through_the_masks(monkeypatch):
    seen = []
    monkeypatch.setattr(
        gate, "materialize", lambda plan: [gate.CONF_VIEW] + plan.argv[1:]
    )
    monkeypatch.setattr(
        gate,
        "run_conf",
        lambda command: (
            seen.append(command)
            or gate.Result(0, b"DB_PASSWORD=***\nPORT=8080\n", False, False)
        ),
    )
    out, err = io.BytesIO(), io.BytesIO()
    code = gate.main([], {"SSH_ORIGINAL_COMMAND": "conf /var/www/app/.env"}, out, err)
    assert (code, out.getvalue(), err.getvalue()) == (
        0,
        b"DB_PASSWORD=***\nPORT=8080\n",
        b"",
    )
    assert seen == [[gate.CONF_VIEW, "/var/www/app/.env"]]
