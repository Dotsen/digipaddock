"""kd-agy: the Antigravity CLI's Google login of a council pool's agent, under root (KD-9502).

    kd-agy login <agent>    agy at the owner's terminal as the agent's user: its Google sign-in (a link to open
                            elsewhere, the code pasted back), stored by agy for that user
    kd-agy probe <agent>    what a council critic needs of that login: agy --version, agy models, then one
                            agy -p with --output-format json, stdin /dev/null and no terminal (a session of its own);
                            prints what agy answered and the names (never the contents) of the user's ~/.gemini

<agent> is one of AGENTS — the users the council's critics run as (kd.cabinet.councils.POOLS). agy runs as that
user with a clean environment (its HOME, PATH, the vendor's self-update off), from an empty directory of its own;
the binary is root's (common/install/agy_setup.sh). The login is the owner's: a Google account of the factory, one
sign-in per user. probe exits 0 when agy -p answered status SUCCESS with a response, 1 otherwise; 2 usage.
"""

import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kd import naming  # noqa: E402

DIR = "/opt/digipaddock-agy"
BIN = DIR + "/agy"
HINT = "agy_setup.sh install"
AGENTS = ("analyst", "dev")  # councils.POOLS: brief, code
PROMPT = "Reply with exactly one word: pong"
PROBE_TIMEOUT = 300  # seconds for agy -p; models and --version get 60
STATE = ".gemini"  # agy's state in the user's home; agent sessions are denied it (kd.policy)
LISTED = 60  # names of ~/.gemini printed at most
USAGE = "usage: kd-agy login <agent> | probe <agent>; agents: " + ", ".join(AGENTS)


class AgyError(RuntimeError):
    pass


def user_of(agent: str, prefix: Optional[str] = None) -> str:
    if agent not in AGENTS:
        raise AgyError(
            "no council pool runs as {!r}; agents: {}".format(agent, ", ".join(AGENTS))
        )
    return naming.agent_user(agent, prefix)


def environment(user: str, home: str, term: str = "") -> Dict[str, str]:
    """What agy sees: nothing of root's environment, its self-update off (the binary is root's in any case)."""
    env = {
        "HOME": home,
        "USER": user,
        "LOGNAME": user,
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
    }
    if term:
        env["TERM"] = term
    return env


def command(
    user: str, env: Dict[str, str], args: Sequence[str], *, binary: str = BIN
) -> List[str]:
    return [
        "runuser",
        "-u",
        user,
        "--",
        "/usr/bin/env",
        "-i",
        *("{}={}".format(k, v) for k, v in sorted(env.items())),
        binary,
        *args,
    ]


def probe_args(prompt: str = PROMPT) -> List[str]:
    return ["-p", prompt, "--output-format", "json"]


def verdict(stdout: str) -> Dict[str, object]:
    """agy -p's JSON envelope read: ok, status, response, error, usage; a text that is not one is no answer."""
    try:
        data = json.loads(stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {
            "ok": False,
            "status": "",
            "response": "",
            "error": "no JSON envelope on stdout",
            "usage": None,
        }
    response = data.get("response") if isinstance(data.get("response"), str) else ""
    status = data.get("status") if isinstance(data.get("status"), str) else ""
    return {
        "ok": status == "SUCCESS" and bool(response.strip()),
        "status": status,
        "response": response,
        "error": data.get("error") or "",
        "usage": data.get("usage"),
    }


def state_names(home: str, limit: int = LISTED) -> List[str]:
    """The names under ~/.gemini, two levels deep — where agy keeps its state; never a file's content."""
    root = Path(home) / STATE
    if not root.is_dir():
        return []
    names = []
    for first in sorted(root.iterdir()):
        names.append(
            first.name + ("/" if first.is_dir() and not first.is_symlink() else "")
        )
        if first.is_dir() and not first.is_symlink():
            names.extend(
                "{}/{}".format(first.name, p.name) for p in sorted(first.iterdir())
            )
    return names[:limit] + (
        ["… {} more".format(len(names) - limit)] if len(names) > limit else []
    )


def _scratch(user: str) -> str:
    """An empty directory of the user's own: agy's workspace, removed after."""
    path = tempfile.mkdtemp(prefix="kd-agy.")
    entry = pwd.getpwnam(user)
    os.chown(path, entry.pw_uid, entry.pw_gid)
    return path


def login(
    agent: str, *, run: Callable = subprocess.run, prefix: Optional[str] = None
) -> int:
    user = user_of(agent, prefix)
    home = naming.home(user)
    print(
        "kd-agy: agy as {} — sign in with the factory's Google account (open the link elsewhere, paste the code "
        "back); then leave agy (/exit or Ctrl+C twice) and run: kd-agy probe {}".format(
            user, agent
        )
    )
    scratch = _scratch(user)
    try:
        env = environment(user, home, os.environ.get("TERM", ""))
        return run(command(user, env, []), cwd=scratch, check=False).returncode
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def probe(
    agent: str,
    *,
    run: Callable = subprocess.run,
    prefix: Optional[str] = None,
    out=None,
) -> int:
    out = out or sys.stdout
    user = user_of(agent, prefix)
    home = naming.home(user)
    env = environment(user, home)
    scratch = _scratch(user)

    def agy(args, timeout):
        # stdin /dev/null and a session of its own: agy has no terminal, as in a worker job
        try:
            return run(
                command(user, env, args),
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                args, 124, "", "timed out after {} s".format(timeout)
            )

    def tail(text, lines=20):
        return "\n".join((text or "").strip().splitlines()[-lines:])

    try:
        version = agy(["--version"], 60)
        print(
            "agy --version ({}): exit {} {}".format(
                user, version.returncode, tail(version.stdout, 1)
            ),
            file=out,
        )
        models = agy(["models"], 60)
        print("agy models: exit {}".format(models.returncode), file=out)
        if models.stdout.strip():
            print(models.stdout.rstrip(), file=out)
        if models.returncode and models.stderr.strip():
            print(tail(models.stderr), file=out)
        answer = agy(probe_args(), PROBE_TIMEOUT)
        seen = verdict(answer.stdout)
        print(
            "agy -p: exit {}, status {}".format(
                answer.returncode, seen["status"] or "-"
            ),
            file=out,
        )
        print(
            "response: {}".format(str(seen["response"]).strip()[:500] or "-"), file=out
        )
        if seen["error"]:
            print("error: {}".format(str(seen["error"])[:1000]), file=out)
        if seen["usage"] is not None:
            print(
                "usage: {}".format(json.dumps(seen["usage"], sort_keys=True)), file=out
            )
        if answer.stderr.strip():
            print("stderr:\n{}".format(tail(answer.stderr)), file=out)
        names = state_names(home)
        print(
            "~/{} of {}: {}".format(STATE, user, ", ".join(names) if names else "none"),
            file=out,
        )
        ok = seen["ok"] and answer.returncode == 0
        print("kd-agy probe {}: {}".format(agent, "ok" if ok else "failed"), file=out)
        return 0 if ok else 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ("login", "probe"):
        print(USAGE, file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("kd-agy: root is required", file=sys.stderr)
        return 1
    if not os.path.isfile(BIN):
        print("kd-agy: no {} — root installs it: {}".format(BIN, HINT), file=sys.stderr)
        return 1
    try:
        return (login if argv[0] == "login" else probe)(argv[1])
    except (AgyError, naming.NamingError, KeyError) as exc:
        print("kd-agy: {}".format(exc), file=sys.stderr)
        return 2 if isinstance(exc, AgyError) else 1


if __name__ == "__main__":
    sys.exit(main())
