#!/usr/bin/python3
"""agent-conf-view: an application's config.ini or .env with its values hidden.

    agent-conf-view /var/www/<app>/config.ini
    agent-conf-view            the path is the only line of stdin

The agent-ro-gate runs it for the form `conf <path>`: first as agent-ro, and through sudo -n when the file is not
readable to it (exit code 13). The gate gives the path on stdin, so the sudoers line is the exact form without
arguments, like every other one. It prints what a reader needs to see that a parameter exists and how it is
switched, and nothing a secret can live in:

  [section]       as written; a header with unusual characters is `[***]`
  NAME=value      the value only when it is empty, a flag (0 1 true false yes no on off) or a number of at most ten
                  digits, and the name is not secret-like; otherwise NAME=***

Comments, continuation lines, everything inside a quoted value that runs over several lines or between
-----BEGIN and -----END, and every line that is not a pair are not printed; the last line says how many.

The path is checked here again (the gate's check is not trusted by a root helper): absolute, no `..`, under ROOTS,
and both the name as given and the real file's name are of the family (config.ini*, .env*, *.env). Exit codes:
0 — printed, 2 — the path is refused, 13 — no permission, 1 — anything else.

Python 3.6+ and stdlib only: the gate's targets include AlmaLinux 8 with the system Python 3.6."""

import os
import posixpath
import re
import stat
import sys

LIMIT = 1024 * 1024
PATH_MAX = 4096
ROOTS = ("/var/www", "/opt", "/etc")
# the gate's FORBIDDEN patterns of the same files, on the file name
FAMILY = tuple(
    re.compile(p, re.ASCII)
    for p in (r"^[.#]?config\.ini([.~_#-].*)?$", r"^\.env([.~_-].*)?$", r"\.env$")
)
SECTION = re.compile(r"^\[(.*)\]$", re.ASCII)
SECTION_NAME = re.compile(r"^[A-Za-z0-9_.: -]{1,80}$", re.ASCII)
PAIR = re.compile(
    r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]{0,79})\s*=(?!=)(.*)$", re.ASCII
)
PLAIN = re.compile(  # a number: ten digits in all, a decimal point among them or not
    r"^(?:|0|1|true|false|yes|no|on|off|[+-]?(?=(?:\d\.?){1,10}$)\d+(?:\.\d+)?)$",
    re.ASCII | re.I,
)
INLINE_COMMENT = re.compile(r"\s[#;]", re.ASCII)
# a name with one of these anywhere, or with one of the short words as a whole part (sms_code, not encode), keeps
# even a number hidden: a PIN, a numeric password
SECRET_PARTS = (
    "pass",
    "pwd",
    "secret",
    "token",
    "key",
    "credential",
    "cookie",
    "salt",
    "otp",
    "seed",
    "signature",
)
SECRET_WORDS = frozenset(("pin", "sig", "code"))
NAME_SPLIT = re.compile(r"[_.-]+")
PEM_BEGIN, PEM_END = "-----BEGIN", "-----END"
MASK = "***"
_NOFOLLOW = (
    getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


class Refused(Exception):
    """The path is not one this helper reads."""


def secret_name(name):
    low = name.lower()
    return any(part in low for part in SECRET_PARTS) or any(
        word in SECRET_WORDS for word in NAME_SPLIT.split(low)
    )


def _closing(text, quote):
    """Where the quote closes in text (a backslash before it keeps it open), -1 when it does not."""
    match = re.search(r"(?<!\\)" + quote, text)
    return match.start() if match else -1


def _continues(text):
    """The line ends with a backslash of its own (an odd run of them): the next line is the same value going on."""
    stripped = text.rstrip(" \t")
    return (len(stripped) - len(stripped.rstrip("\\"))) % 2 == 1


def _value(raw):
    """(what to print or None to hide, the quote character a value left open or None)."""
    value = raw.strip(" \t")
    if value[:1] in ("'", '"'):
        end = _closing(value[1:], value[0])
        if end < 0:
            return None, value[0]
        rest = value[end + 2 :].strip(" \t")
        if rest and rest[0] not in "#;":
            return None, None
        value = value[1 : end + 1]
    else:
        value = INLINE_COMMENT.split(value, 1)[0].rstrip(" \t")
    return (value if PLAIN.match(value) else None), None


def view(data):
    """(the hidden view of a config file's bytes, how many of its lines are not printed)."""
    text = data.decode("utf-8", "replace")
    if text.startswith("﻿"):
        text = text[1:]
    out, hidden = [], 0
    indent = None  # of the last pair; None after a section header: its first line sets the depth
    quote = None  # the quote of a value still open
    pem = False
    joined = (
        False  # the line above ended with a backslash: this one is its value going on
    )
    for line in text.split(
        "\n"
    ):  # not splitlines(): a form feed inside a value must not start a "line"
        line = line.rstrip("\r")
        if not line.strip():
            joined = False
            continue
        if joined and not (pem or quote):
            hidden += 1
            joined = _continues(line)
            continue
        if pem or quote:
            hidden += 1
            if pem:
                if PEM_END not in line:
                    continue
                pem, line = False, line.split(PEM_END, 1)[1]
            if quote and _closing(line, quote) >= 0:
                quote = None
            continue
        if PEM_BEGIN in line and PEM_END not in line.split(PEM_BEGIN, 1)[1]:
            pem = True
        body = line.strip(" \t")
        depth = len(line) - len(line.lstrip(" \t"))
        if indent is not None and depth > indent:  # a continuation of the value above
            hidden += 1
            continue
        section = SECTION.match(body)
        if section:
            out.append(
                "[%s]"
                % (section.group(1) if SECTION_NAME.match(section.group(1)) else MASK)
            )
            indent = None
            continue
        pair = PAIR.match(body)
        if not pair:
            hidden += 1
            joined = _continues(body)
            continue
        indent = depth
        value, quote = _value(pair.group(2))
        joined = quote is None and _continues(pair.group(2))
        out.append(
            pair.group(1)
            + "="
            + (MASK if value is None or secret_name(pair.group(1)) else value)
        )
    if hidden:
        out.append("[agent-conf-view: не показано строк: %d]" % hidden)
    return ("".join(row + "\n" for row in out)).encode("utf-8"), hidden


def realpath(path):
    """The path with symlinks resolved; on Windows (local tests) — normalization only."""
    return os.path.realpath(path) if os.name == "posix" else posixpath.normpath(path)


def _within(path):
    return any(path.startswith(root + "/") for root in ROOTS)


def _family(path):
    name = posixpath.basename(path)
    return any(pattern.search(name) for pattern in FAMILY)


def check(path):
    """The real path of a file of the family under ROOTS; Refused otherwise."""
    if not path.startswith("/") or path.endswith("/") or "\x00" in path:
        raise Refused("нужен абсолютный путь к файлу: " + path.replace("\x00", "?"))
    if ".." in path.split("/"):
        raise Refused("'..' в пути запрещено: " + path)
    clean = posixpath.normpath(re.sub("/+", "/", path))
    real = realpath(clean)
    for candidate in (clean, real):
        if not _within(candidate):
            raise Refused("путь вне каталогов %s: %s" % (", ".join(ROOTS), path))
        if not _family(candidate):
            raise Refused("здесь читаются только config.ini*, .env* и *.env: " + path)
    return real


def read(path):
    fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("не обычный файл")
        if info.st_size > LIMIT:
            raise OSError("файл больше %d КБ" % (LIMIT // 1024))
        data = os.read(fd, LIMIT + 1)
        while 0 < len(data) <= LIMIT:
            chunk = os.read(fd, LIMIT + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    if len(data) > LIMIT:
        raise OSError("файл больше %d КБ" % (LIMIT // 1024))
    return data


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out, err = sys.stdout.buffer, sys.stderr.buffer

    def fail(code, text):
        err.write(("agent-conf-view: %s\n" % text).encode("utf-8", "replace"))
        err.flush()
        return code

    if (
        not argv
    ):  # the form sudoers allows: no arguments, the path is the only line of stdin
        lines = (
            sys.stdin.buffer.read(PATH_MAX + 2).decode("utf-8", "replace").split("\n")
        )
        argv = (
            lines[:1]
            if lines[1:] in ([], [""]) and 0 < len(lines[0]) <= PATH_MAX
            else []
        )
    if len(argv) != 1 or argv[0].startswith("-"):
        return fail(
            2, "нужен один путь: agent-conf-view /var/www/<приложение>/config.ini"
        )
    path = argv[0]
    try:
        data = read(check(path))
    except Refused as exc:
        return fail(2, "отказ: %s" % exc)
    except PermissionError:
        return fail(13, "нет прав на чтение: " + path)
    except OSError as exc:
        return fail(1, "не прочитан %s: %s" % (path, exc.strerror or exc))
    out.write(view(data)[0])
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
