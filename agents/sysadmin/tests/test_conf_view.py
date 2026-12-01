import importlib.util
import io
import os
import posixpath
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from gate import agent_conf_view as cv

SOURCE = Path(cv.__file__)
VERMIN = "import sys; from vermin.main import main; sys.argv[0] = 'vermin'; main()"
posix = pytest.mark.skipif(os.name != "posix", reason="reads real files")


def shown(text):
    data, hidden = cv.view(text.encode("utf-8"))
    return data.decode("utf-8").splitlines(), hidden


def test_names_stay_and_values_are_hidden():
    lines, hidden = shown(
        "DB_HOST=db.internal\nDB_URL=mysql://app:hunter2@db/app\nAPP_NAME=shop\nREGION = eu-west\n"
    )
    assert lines == ["DB_HOST=***", "DB_URL=***", "APP_NAME=***", "REGION=***"]
    assert hidden == 0


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0",
        "1",
        "true",
        "False",
        "YES",
        "no",
        "on",
        "Off",
        "8080",
        "-5",
        "+3",
        "0.25",
        "1234567890",
    ],
)
def test_numbers_flags_and_empty_values_are_shown(value):
    assert shown("WORKERS=%s\n" % value)[0] == ["WORKERS=" + value]


@pytest.mark.parametrize(
    "value",
    [
        "12345678901",
        "1.2.3",
        "0x1F",
        "1e9",
        "5 workers",
        "a1",
        "none",
        "null",
        "1,2",
        "10.0.0.5",
        "08:00",
    ],
)
def test_anything_else_is_hidden(value):
    assert shown("WORKERS=%s\n" % value)[0] == ["WORKERS=***"]


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "DB_PASSWORD",
        "db_pass",
        "PWD",
        "API_KEY",
        "apikey",
        "SECRET",
        "auth_token",
        "PIN",
        "sms_code",
        "OTP_DIGITS",
        "salt",
        "SIG",
        "cookie_ttl",
        "private.seed",
        "signature-ttl",
    ],
)
def test_a_secret_name_hides_even_a_number_or_an_empty_value(name):
    assert shown("%s = 1\n%s=\n" % (name, name))[0] == [name + "=***", name + "=***"]


def test_names_that_only_contain_a_short_secret_word_keep_their_numbers():
    assert shown("PING_INTERVAL=5\nENCODE=1\nDESIGN=0\n")[0] == [
        "PING_INTERVAL=5",
        "ENCODE=1",
        "DESIGN=0",
    ]


def test_quotes_and_a_trailing_comment_do_not_hide_a_number():
    lines, _ = shown(
        'A="5"\nB=\'true\'\nC=8080 # the port\nD=1 ; note\nE="7" # seven\n'
    )
    assert lines == ["A=5", "B=true", "C=8080", "D=1", "E=7"]


def test_text_after_a_closing_quote_hides_the_value():
    assert shown('A="5"x\n')[0] == ["A=***"]


def test_comments_are_not_printed_and_are_counted():
    lines, hidden = shown("# old password: hunter2\n; DB_PASSWORD=hunter2\n\nPORT=1\n")
    assert lines == ["PORT=1", "[agent-conf-view: не показано строк: 2]"]
    assert hidden == 2


def test_export_and_crlf_and_bom():
    assert shown("﻿export PORT=1\r\nexport  NAME=x\r\n")[0] == ["PORT=1", "NAME=***"]


def test_sections_are_shown_and_a_strange_one_is_masked():
    lines, _ = shown("[database]\nport=3306\n[app: main-1.2]\n[hunter2/secret$]\n[]\n")
    assert lines == ["[database]", "port=3306", "[app: main-1.2]", "[***]", "[***]"]


def test_a_quoted_value_over_several_lines_gives_no_names():
    text = 'KEY="line one\nINNER=1\ntail=\nlast line"\nPORT=1\n'
    lines, hidden = shown(text)
    assert lines == ["KEY=***", "PORT=1", "[agent-conf-view: не показано строк: 3]"]
    assert hidden == 3


def test_an_unclosed_quote_hides_the_rest():
    lines, hidden = shown("MOTTO='never closed\nPORT=1\nDEBUG=0\n")
    assert lines == ["MOTTO=***", "[agent-conf-view: не показано строк: 2]"]


def test_a_pem_block_gives_no_names():
    begin = (
        "-----BEGIN " + "PRIVATE KEY-----"
    )  # in two parts: the privacy scanner reads this file too
    text = (
        "TLS_KEY=" + begin + "\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nQUJDREVGR0g=\n"
        "-----END PRIVATE KEY-----\nPORT=1\n-----BEGIN CERTIFICATE-----\nabc=\n-----END CERTIFICATE-----\n"
    )
    lines, hidden = shown(text)
    assert lines == ["TLS_KEY=***", "PORT=1", "[agent-conf-view: не показано строк: 6]"]


def test_an_indented_continuation_gives_no_names():
    text = "cert = MIIB\n    QUJDREVGR0g=\n    port=1\nnext = 2\n"
    lines, hidden = shown(text)
    assert lines == ["cert=***", "next=2", "[agent-conf-view: не показано строк: 2]"]


def test_a_value_continued_with_a_backslash_gives_no_names():
    """systemd's EnvironmentFile syntax: the next line is the value going on, and a base64 line ending in `=`
    looks like a name with an empty value (the review of KD-9509)."""
    text = "APP_KEY=abc\\\ndGhpc2lzYXNlY3JldGtleXZhbHVl\\\nZm9ydGVzdA=\nPORT=1\n"
    lines, hidden = shown(text)
    assert lines == ["APP_KEY=***", "PORT=1", "[agent-conf-view: не показано строк: 2]"]
    # a doubled backslash is a backslash, not a continuation; a blank line ends one
    assert shown("DIR=C:\\\\\nPORT=1\n")[0] == ["DIR=***", "PORT=1"]
    assert shown("KEY=abc\\\n\nPORT=1\n")[0] == ["KEY=***", "PORT=1"]
    # a line that is no pair and ends with a backslash hides the next one too
    assert shown("some text \\\nc2VjcmV0=\nPORT=1\n")[0] == [
        "PORT=1",
        "[agent-conf-view: не показано строк: 2]",
    ]


@pytest.mark.parametrize(
    "value", ["12345678901", "1234567890.1", "123456.78901", "-12345678901"]
)
def test_a_number_of_more_than_ten_digits_is_hidden(value):
    assert shown("ACCOUNT=%s\n" % value)[0] == ["ACCOUNT=***"]


@pytest.mark.parametrize("value", ["123456789.1", "1234.567890", "-1234567890"])
def test_a_number_of_ten_digits_in_all_is_shown(value):
    assert shown("RATIO=%s\n" % value)[0] == ["RATIO=" + value]


def test_indented_keys_under_a_section_are_keys():
    assert shown("[db]\n  host = x\n  port = 3306\n[web]\n\tworkers=4\n")[0] == [
        "[db]",
        "host=***",
        "port=3306",
        "[web]",
        "workers=4",
    ]


def test_lines_that_are_not_pairs_are_hidden():
    lines, hidden = shown(
        "just words\nname: value\na == b\n9lives=1\nQUJD+RUY=\nna me=1\n"
        + "n" * 81
        + "=1\n"
    )
    assert lines == ["[agent-conf-view: не показано строк: 7]"]


def test_bytes_that_are_not_text_do_not_crash():
    data, hidden = cv.view(b"PORT=1\n\xff\xfe\x00=1\nA\x00B=1\n")
    assert data.decode("utf-8").splitlines() == [
        "PORT=1",
        "[agent-conf-view: не показано строк: 2]",
    ]


FAMILY_NAMES = [
    "config.ini",
    ".config.ini",
    "config.ini.bak",
    "config.ini-prod",
    "config.ini_old",
    "#config.ini#",
    ".env",
    ".env.production",
    ".env-old",
    ".env_local",
    ".env~",
    "daemon-shop.env",
    "proxyd.env",
]
OTHER_NAMES = [
    "shadow",
    "settings.ini",
    "config.inix",
    "env",
    "x.env.bak",
    "config.json",
    "id_ed25519",
    ".environment",
]


@pytest.mark.parametrize("name", FAMILY_NAMES)
def test_family_names(name, monkeypatch):
    monkeypatch.setattr(cv, "realpath", posixpath.normpath)
    assert cv.check("/var/www/app/" + name) == "/var/www/app/" + name


@pytest.mark.parametrize("name", OTHER_NAMES)
def test_other_names_are_refused(name, monkeypatch):
    monkeypatch.setattr(cv, "realpath", posixpath.normpath)
    with pytest.raises(cv.Refused):
        cv.check("/var/www/app/" + name)


@pytest.mark.parametrize(
    "path",
    [
        "var/www/app/.env",
        "/var/www/app/../../etc/.env",
        "/root/.env",
        "/home/app/.env",
        "/tmp/.env",
        "/.env",
        "/var/www/app/.env/",
        "/proc/1/.env",
        "/var/www/a\x00/.env",
        "/var/wwwx/.env",
    ],
)
def test_paths_outside_the_roots_are_refused(path, monkeypatch):
    monkeypatch.setattr(cv, "realpath", posixpath.normpath)
    with pytest.raises(cv.Refused):
        cv.check(path)


@pytest.mark.parametrize(
    "target", ["/etc/shadow", "/root/app/.env", "/var/www/app/keys.json"]
)
def test_a_symlink_out_of_the_family_or_the_roots_is_refused(target, monkeypatch):
    monkeypatch.setattr(cv, "realpath", lambda p: target)
    with pytest.raises(cv.Refused):
        cv.check("/var/www/app/.env")


def test_a_symlink_inside_the_family_gives_the_real_path(monkeypatch):
    monkeypatch.setattr(cv, "realpath", lambda p: "/opt/shared/config.ini")
    assert cv.check("/var/www/app/.env") == "/opt/shared/config.ini"


def run(tmp_path, monkeypatch, argv, capsysbinary, stdin=b""):
    monkeypatch.setattr(cv, "ROOTS", (str(tmp_path),))
    monkeypatch.setattr(
        cv.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(stdin))
    )
    code = cv.main(argv)
    out, err = capsysbinary.readouterr()
    return code, out.decode("utf-8"), err.decode("utf-8")


@posix
def test_main_prints_the_view(tmp_path, monkeypatch, capsysbinary):
    (tmp_path / ".env").write_text("DB_PASSWORD=hunter2\nPORT=8080\n")
    code, out, err = run(tmp_path, monkeypatch, [str(tmp_path / ".env")], capsysbinary)
    assert (code, out, err) == (0, "DB_PASSWORD=***\nPORT=8080\n", "")


@posix
def test_main_takes_the_path_from_stdin_when_there_is_no_argument(
    tmp_path, monkeypatch, capsysbinary
):
    """The form sudoers allows: no arguments, so its line needs no wildcard."""
    (tmp_path / ".env").write_text("PORT=8080\n")
    path = str(tmp_path / ".env").encode()
    assert run(tmp_path, monkeypatch, [], capsysbinary, path + b"\n")[:2] == (
        0,
        "PORT=8080\n",
    )
    assert run(tmp_path, monkeypatch, [], capsysbinary, path)[0] == 0
    for stdin in (b"", b"\n", path + b"\n" + path + b"\n", b"x" * 5000):
        code, out, err = run(tmp_path, monkeypatch, [], capsysbinary, stdin)
        assert code == 2 and out == "" and "agent-conf-view" in err


@posix
def test_main_refuses_a_wrong_name_and_wrong_arguments(
    tmp_path, monkeypatch, capsysbinary
):
    (tmp_path / "notes.txt").write_text("PORT=1\n")
    (tmp_path / ".env").write_text("PORT=1\n")
    for argv in (
        [str(tmp_path / "notes.txt")],
        [],
        [str(tmp_path / ".env"), str(tmp_path / ".env")],
        ["--help"],
    ):
        code, out, err = run(tmp_path, monkeypatch, argv, capsysbinary)
        assert code == 2 and out == "" and "agent-conf-view" in err


@posix
def test_main_refuses_a_symlink_to_another_file(tmp_path, monkeypatch, capsysbinary):
    (tmp_path / "secret.txt").write_text("PORT=1\n")
    (tmp_path / ".env").symlink_to(tmp_path / "secret.txt")
    code, out, _ = run(tmp_path, monkeypatch, [str(tmp_path / ".env")], capsysbinary)
    assert (code, out) == (2, "")


@posix
def test_main_reads_through_a_symlink_inside_the_family(
    tmp_path, monkeypatch, capsysbinary
):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "config.ini").write_text("port=1\n")
    (tmp_path / ".env").symlink_to(tmp_path / "shared" / "config.ini")
    code, out, _ = run(tmp_path, monkeypatch, [str(tmp_path / ".env")], capsysbinary)
    assert (code, out) == (0, "port=1\n")


@posix
def test_main_says_13_when_the_file_is_not_readable(
    tmp_path, monkeypatch, capsysbinary
):
    monkeypatch.setattr(
        cv.os,
        "open",
        lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")),
    )
    code, out, err = run(tmp_path, monkeypatch, [str(tmp_path / ".env")], capsysbinary)
    assert (code, out) == (13, "")


@posix
def test_main_says_1_for_a_missing_file_a_directory_and_a_big_file(
    tmp_path, monkeypatch, capsysbinary
):
    (tmp_path / "config.ini").mkdir()
    (tmp_path / ".env.big").write_bytes(b"A=1\n" * (cv.LIMIT // 4 + 1))
    for name in (".env", "config.ini", ".env.big"):
        code, out, err = run(
            tmp_path, monkeypatch, [str(tmp_path / name)], capsysbinary
        )
        assert code == 1 and out == "" and "agent-conf-view" in err


def test_stdlib_only():
    imports = set(
        re.findall(r"^(?:import|from) (\w+)", SOURCE.read_text(encoding="utf-8"), re.M)
    )
    assert imports <= {"os", "posixpath", "re", "stat", "sys"}


@pytest.mark.skipif(
    importlib.util.find_spec("vermin") is None,
    reason="vermin не установлен (requirements-dev.txt)",
)
def test_runs_on_python_36():
    proc = subprocess.run(
        [sys.executable, "-c", VERMIN, "--no-tips", str(SOURCE)],
        capture_output=True,
        text=True,
    )
    match = re.search(r"Minimum required versions:.*?3\.(\d+)", proc.stdout)
    assert match and int(match.group(1)) <= 6, proc.stdout + proc.stderr
