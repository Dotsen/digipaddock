"""kd-devcheck-main run — the check of the projects' target heads (digipaddock-devcheck-main.timer, KD-9573).

Root runs it every few minutes. For every project of /etc/digipaddock/repos.json whose passport names a contour of
the release tree and required profiles (``checks``), it reads the head of the project's base branch and of the
contour's other components with ``git ls-remote`` and the read key of the repo user (as dev.check and kd-vulnscan
fetch), and asks the cabinet's root ``devcheck.main``. What runs is the cabinet's to decide: a new head is checked
now, the same head again a day after its verdict, sooner after an end that said nothing of the code (KD-9573,
``kd.cabinet.devchecks.main_request``). A merge through kd-merge asks the same right away; this timer catches every
other change of a head (a push the forge allowed, a merge by hand) within its period and the day's re-check. The
check itself is the contour's dev.check: nothing of the code runs here.
"""

import os
import re
import sys
from typing import Callable, Optional

from kd import contours as contour_file
from kd import naming, repo_sync

GIT_TIMEOUT = 120
TIMEOUT_S = (
    60,
    3600,
)  # the cabinet's dev.check limits (kd.cabinet.devchecks.TIMEOUT_S)
DEFAULT_TIMEOUT_S = 1800
REPOS = "/etc/digipaddock/repos.json"
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")


class MainError(Exception):
    pass


def passports(path: str = REPOS) -> dict:
    """project -> (contour, required profiles, timeout_s) of the projects whose passport checks anything; a
    malformed ``checks`` is that project's error, not the others'."""
    import json

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    found = {}
    for name, item in data.items() if isinstance(data, dict) else ():
        checks = item.get("checks") if isinstance(item, dict) else None
        if not isinstance(checks, dict):
            continue
        contour, profiles = checks.get("contour", ""), checks.get("profiles", {})
        timeout = checks.get("timeout_s", DEFAULT_TIMEOUT_S)
        if not (
            isinstance(contour, str) and _NAME.fullmatch(contour)
        ) or not isinstance(profiles, dict):
            continue
        required = [
            p
            for p, spec in profiles.items()
            if _NAME.fullmatch(str(p))
            and isinstance(spec, dict)
            and spec.get("required") is True
        ]
        if not required or isinstance(timeout, bool) or not isinstance(timeout, int):
            continue
        found[name] = (contour, required, max(TIMEOUT_S[0], min(timeout, TIMEOUT_S[1])))
    return found


def head(git: Callable, url: str, branch: str) -> str:
    """The branch's head as the forge has it now."""
    rc, out = git(["ls-remote", "--exit-code", url, f"refs/heads/{branch}"])
    sha = out.split()[0].lower() if rc == 0 and out.split() else ""
    if not _SHA.fullmatch(sha):
        raise MainError(f"git ls-remote {branch}: exit {rc}: {out.strip()[-200:]}")
    return sha


def requests(
    *, git: Callable, repos: dict, host: dict, checks: dict, contours: dict
) -> tuple:
    """([devcheck.main request], [error line]) — one per project the passports check."""
    out, errors = [], []
    url = host["forge_ssh_url"]
    for project in sorted(checks):
        contour_name, profiles, timeout = checks[project]
        contour = contours.get(contour_name)
        try:
            if project not in repos:
                raise MainError("not a project of repos.json")
            if contour is None or project not in contour.components:
                raise MainError(
                    f"not in the contour {contour_name} of the release tree"
                )
            others = {}
            for name in sorted(contour.components):
                if name != project:
                    if name not in repos:
                        raise MainError(
                            f"the component {name} is not a project of repos.json"
                        )
                    repo, base = repos[name]
                    others[name] = head(git, url.replace("{repo}", repo), base)
            repo, base = repos[project]
            out.append(
                {
                    "project": project,
                    "repo": repo,
                    "head": head(git, url.replace("{repo}", repo), base),
                    "target": base,
                    "profiles": profiles,
                    "contour": contour_name,
                    "timeout_s": timeout,
                    "set": others,
                }
            )
        except MainError as exc:
            errors.append(f"kd-devcheck-main: {project}: {exc}")
    return out, errors


def run(
    *,
    git: Callable,
    client,
    repos: dict,
    host: dict,
    checks: dict,
    contours: dict,
    log: Callable = print,
) -> int:
    from kd.cabinet.client import CabinetError

    asked, errors = requests(
        git=git, repos=repos, host=host, checks=checks, contours=contours
    )
    for line in errors:
        log(line)
    failed = len(errors)
    for request in asked:
        try:
            answer = client.call({**request, "op": "devcheck.main"})
        except (CabinetError, OSError, ValueError) as exc:
            log(
                f"kd-devcheck-main: {request['project']}: the cabinet did not take it ({getattr(exc, 'kind', '')}: "
                f"{exc})"
            )
            failed += 1
            continue
        op = answer.get("operation") or {}
        log(
            f"kd-devcheck-main: {request['project']} {request['target']} {request['head'][:12]}: "
            f"{'queued' if answer.get('created') else 'known'} {str(op.get('id', ''))[:12]} {op.get('state', '')}"
        )
    return 1 if failed else 0


def _capture(argv: list, env=None) -> tuple:
    import subprocess

    try:
        proc = subprocess.run(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]}: timed out after {GIT_TIMEOUT} s"
    except OSError as exc:
        return 127, f"{argv[0]}: {exc.__class__.__name__}"
    return proc.returncode, proc.stdout[-4096:].decode("utf-8", "replace")


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["run"]:
        print("usage: kd-devcheck-main run", file=sys.stderr)
        return 2
    import pwd

    from kd.cabinet import client as cabinet_client

    try:
        host, repos = naming.load_host(), repo_sync.load_repos()
        checks, contours = passports(), contour_file.load()
        key = os.path.join(
            pwd.getpwnam(naming.service_user("repo")).pw_dir,
            ".ssh",
            "repo_sync_ed25519",
        )
    except (
        naming.NamingError,
        repo_sync.SyncError,
        contour_file.ContourError,
        KeyError,
        OSError,
        ValueError,
    ) as exc:
        print(f"kd-devcheck-main: {exc}", file=sys.stderr)
        return 1
    env = repo_sync.git_env(os.environ, key=key)
    return run(
        git=lambda a: _capture(["git", *a], env=env),
        client=cabinet_client.Client(),
        repos=repos,
        host=host,
        checks=checks,
        contours=contours,
        log=lambda line: print(line, flush=True),
    )


if __name__ == "__main__":
    sys.exit(main())
