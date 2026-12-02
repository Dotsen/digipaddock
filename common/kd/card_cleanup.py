"""kd-card-cleanup — what a closed card leaves behind on the agents' host leaves with it (KD-9530).

Two entry points:

- ``merged <project> <N> <sha> [--release]`` — dev's ``kd-merge`` wrapper calls it as dev after a merge that went
  through (exit 0, or 3 — merged, the release unconfirmed): the card whose worktree or ``agent/<card>-…`` branch is
  at the PR's head loses its worktree ``work/<Repo>.<card>`` and its branches that ``origin/<target>`` holds after
  ``git fetch origin``.
- ``run [--report] [--days N]`` — the daily root job (digipaddock-card-cleanup.timer): a card in Done or Cancelled
  for ``N`` (7) days or more, closed no earlier than the job's first run and not back in work since, loses
  ``work/tmp/cards/<card>/`` of every registered agent and dev's worktree and merged branches by the same rules.
  ``--report`` deletes nothing (it lists what is due). Every run ends with the summary of what accumulated before
  the first run: the daily job never deletes that.
- ``run --include-accumulated [--report]`` — the one-time cleanup of that (KD-9546), the factory's
  ``card-cleanup accumulated`` with the owner's signature: the same rules without the boundary, which then goes
  back to ``now - N`` days (what closed before it went through this run); the folders of dev's ``work/`` that are
  neither a clone nor a card's worktree are listed one by one for the owner's decision, never deleted.
- ``remove-other`` — those listed folders go, as dev, once the owner decided so (the factory's
  ``card-cleanup other``, signed on its own).

What is never deleted: a worktree with changes or untracked files (the session host's own ``.claude/`` and
``.mcp.json`` excepted), a locked one, or one whose HEAD is not in ``origin/<target>``; a branch with commits outside
``origin/<target>`` or checked out in a worktree; a name not of the card pattern; a link. Each one left is a line with
its reason. Root never deletes by itself: the agent's own user does (``runuser``), and no link is followed.
"""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

if __package__ in (None, ""):  # run as a script: python3 -I …/common/kd/card_cleanup.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from kd import ids, naming  # noqa: E402

AGENTS_ROOT = "/srv/digipaddock-agents"
DEV = (
    "dev"  # the agent whose work/ holds the project clones (dev_agent.repos.AGENT_DIR)
)
REPOS = "/etc/digipaddock/repos.json"
STATE = "/var/lib/digipaddock/card-cleanup/state.json"
SCRIPT = "/opt/digipaddock/common/kd/card_cleanup.py"
KEEP_DAYS = 7
TERMINAL = ("Done", "Cancelled")
TS = "%Y-%m-%dT%H:%M:%SZ"
CARDS_TMP = "work/tmp/cards"
DIR_RE = re.compile(
    r"work/[A-Za-z0-9_.-]{1,64}"
)  # a clone's dir in repos.json (dev_agent.repos.DIR_RE)
BRANCH_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
)  # a target branch (dev_agent.repos.BRANCH_RE)
SHA_RE = re.compile(r"[0-9a-f]{40}")
HOST_FILES = (
    ".claude/",
    ".mcp.json",
)  # what the session host drops into every directory a session enters
EVENTS_PAGE = 50
PATH_ENV = "/usr/local/bin:/usr/bin:/bin"

Run = Callable[..., subprocess.CompletedProcess]


class CleanupError(Exception):
    pass


# --- git, as dev ---------------------------------------------------------------------------------------------------


class Worktree(NamedTuple):
    path: str
    head: str
    branch: str  # refs/heads/… or "" when detached
    locked: bool
    prunable: bool


class Outcome(NamedTuple):
    removed: List[str]
    kept: List[str]  # "<what> — <why>"


def _env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0"})
    return env


def _git(run: Run, cwd: str, *args: str) -> subprocess.CompletedProcess:
    return run(["git", *args], cwd=cwd, capture_output=True, text=True, env=_env())


def _last(proc: subprocess.CompletedProcess) -> str:
    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
    return lines[-1][:200] if lines else f"exit {proc.returncode}"


def worktrees(run: Run, clone: str) -> List[Worktree]:
    """``git worktree list --porcelain -z``: the main worktree first."""
    proc = _git(run, clone, "worktree", "list", "--porcelain", "-z")
    if proc.returncode != 0:
        raise CleanupError(f"git worktree list: {_last(proc)}")
    found = []
    for block in proc.stdout.split("\0\0"):
        fields = [f for f in block.split("\0") if f]
        if not fields or not fields[0].startswith("worktree "):
            continue
        item = {
            "path": fields[0][len("worktree ") :],
            "head": "",
            "branch": "",
            "locked": False,
            "prunable": False,
        }
        for field in fields[1:]:
            key, _, value = field.partition(" ")
            if key == "HEAD":
                item["head"] = value
            elif key == "branch":
                item["branch"] = value
            elif key in ("locked", "prunable"):
                item[key] = True
        found.append(Worktree(**item))
    return found


def card_branches(run: Run, clone: str) -> Dict[str, List[Tuple[str, str]]]:
    """card → [(branch, sha)] of the local ``agent/<card>-<slug>`` branches."""
    proc = _git(
        run,
        clone,
        "for-each-ref",
        "--format=%(refname:strip=2) %(objectname)",
        "refs/heads/agent/",
    )
    if proc.returncode != 0:
        raise CleanupError(f"git for-each-ref: {_last(proc)}")
    pattern = re.compile(r"agent/(" + ids.CARD.pattern + r")-[A-Za-z0-9._-]+")
    found: Dict[str, List[Tuple[str, str]]] = {}
    for line in proc.stdout.splitlines():
        name, _, sha = line.partition(" ")
        match = pattern.fullmatch(name)
        if match and SHA_RE.fullmatch(sha):
            found.setdefault(match.group(1), []).append((name, sha))
    return found


def _host_file(entry: str) -> bool:
    if not entry.startswith("?? "):
        return False
    path = entry[3:]
    return any(path == name or path.endswith("/" + name) for name in HOST_FILES)


def _dirty(run: Run, path: str) -> Optional[str]:
    """The first change or untracked path of a worktree that is not the session host's own; None when clean."""
    proc = _git(
        run,
        path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=normal",
        "--ignore-submodules=none",
    )
    if proc.returncode != 0:
        return f"git status: {_last(proc)}"
    entries = [e for e in proc.stdout.split("\0") if e]
    # a rename's second field (its source) follows it without a status of its own
    for entry in entries:
        if len(entry) > 3 and entry[2] == " " and not _host_file(entry):
            return entry
    return None


def _in_target(run: Run, clone: str, rev: str, bases: Sequence[str]) -> bool:
    return any(
        _git(run, clone, "merge-base", "--is-ancestor", rev, base).returncode == 0
        for base in bases
    )


def _bases(run: Run, clone: str, targets: Sequence[str]) -> List[str]:
    return [
        f"origin/{t}"
        for t in targets
        if _git(
            run,
            clone,
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/remotes/origin/{t}^{{commit}}",
        ).returncode
        == 0
    ]


def clean_git(
    clone: str,
    cards: Iterable[str],
    targets: Sequence[str],
    *,
    run: Run = subprocess.run,
    fetch: bool = True,
) -> Outcome:
    """The cards' worktrees ``<clone>.<card>`` and branches ``agent/<card>-…`` that ``origin/<target>`` holds."""
    removed: List[str] = []
    kept: List[str] = []
    cards = [c for c in cards if ids.CARD.fullmatch(c)]
    if fetch:
        proc = _git(run, clone, "fetch", "--quiet", "origin")
        if proc.returncode != 0:  # older refs only make less look merged: go on
            kept.append(f"{clone}: git fetch origin — {_last(proc)}")
    bases = _bases(run, clone, targets)
    if not bases:
        kept.extend(
            f"{clone}: {card} — no origin/{'|'.join(targets)}" for card in cards
        )
        return Outcome(removed, kept)
    target = "|".join(b for b in bases)
    for card in cards:
        path = f"{clone}.{card}"
        for tree in worktrees(run, clone)[1:]:
            if os.path.normpath(tree.path) != path:
                continue
            why = None
            if tree.locked:
                why = "locked (git worktree lock)"
            elif tree.prunable or not os.path.isdir(path):
                why = "its folder is gone (git worktree prune)"
            elif os.path.islink(path):
                why = "a link"
            else:
                why = _dirty(run, path)
                if why is not None:
                    why = f"changes or untracked files: {why[:120]}"
                elif not _in_target(run, clone, tree.head, bases):
                    why = f"HEAD {tree.head[:7]} is not in {target}"
            if why:
                kept.append(f"worktree {path} — {why}")
                continue
            proc = _git(run, clone, "worktree", "remove", "--force", path)
            if proc.returncode == 0:
                removed.append(f"worktree {path}")
            else:
                kept.append(f"worktree {path} — git worktree remove: {_last(proc)}")
        if os.path.lexists(path) and not any(
            os.path.normpath(t.path) == path for t in worktrees(run, clone)
        ):
            if f"worktree {path}" not in removed:
                kept.append(f"{path} — not a worktree of {clone}")
        live = {
            t.branch[len("refs/heads/") :]
            for t in worktrees(run, clone)
            if t.branch.startswith("refs/heads/")
        }
        for branch, sha in card_branches(run, clone).get(card, []):
            if branch in live:
                kept.append(f"branch {branch} — checked out in a worktree")
            elif not _in_target(run, clone, sha, bases):
                kept.append(f"branch {branch} — commits outside {target}")
            else:
                # the ref goes only while it is still the commit checked above
                proc = _git(run, clone, "update-ref", "-d", f"refs/heads/{branch}", sha)
                if proc.returncode == 0:
                    removed.append(f"branch {branch}")
                else:
                    kept.append(f"branch {branch} — git update-ref: {_last(proc)}")
    return Outcome(removed, kept)


def card_at(run: Run, clone: str, sha: str) -> Optional[str]:
    """The card whose worktree ``<clone>.<card>`` or branch ``agent/<card>-…`` is at ``sha`` (the PR's head)."""
    prefix = clone + "."
    for tree in worktrees(run, clone)[1:]:
        path = os.path.normpath(tree.path)
        if (
            tree.head == sha
            and path.startswith(prefix)
            and ids.CARD.fullmatch(path[len(prefix) :])
        ):
            return path[len(prefix) :]
    for card, branches in sorted(card_branches(run, clone).items()):
        if any(found == sha for _, found in branches):
            return card
    return None


def card_of_merge(
    run: Run, clone: str, sha: str, targets: Sequence[str], depth: int = 200
) -> Optional[str]:
    """The card named in the title of the merge commit of ``sha`` (``<title> (#N)``, the PR's title): when the
    worktree and the branch went on past the PR's head, the card is still the PR's."""
    for base in _bases(run, clone, targets):
        proc = _git(
            run, clone, "log", f"-{depth}", "--merges", "--format=%P%x00%s", base
        )
        for line in proc.stdout.splitlines() if proc.returncode == 0 else ():
            parents, _, subject = line.partition("\0")
            found = ids.IN_TEXT.search(subject)
            if sha in parents.split()[1:] and found:
                return found.group(0)
    return None


# --- the project registry ------------------------------------------------------------------------------------------


class Clone(NamedTuple):
    project: str
    path: str
    targets: Tuple[str, ...]


def load_clones(path: str = REPOS, agents_root: str = AGENTS_ROOT) -> List[Clone]:
    """dev's clones from repos.json: ``dir`` under dev's folder and the targets (the base when none)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise CleanupError(f"{path}: unreadable ({exc.__class__.__name__})") from exc
    if not isinstance(data, dict):
        raise CleanupError(f"{path}: expected an object")
    found = []
    for project, item in sorted(data.items()):
        if not isinstance(item, dict):
            raise CleanupError(f"{path}: {project}: expected an object")
        folder, base = item.get("dir"), item.get("base", "main")
        targets = item.get("targets", [base])
        if (
            not isinstance(folder, str)
            or not DIR_RE.fullmatch(folder)
            or folder in ("work/.", "work/..")
            or not isinstance(targets, list)
            or not targets
            or not all(
                isinstance(t, str) and BRANCH_RE.fullmatch(t) and ".." not in t
                for t in targets
            )
        ):
            raise CleanupError(f"{path}: {project}: bad dir or targets")
        found.append(Clone(project, f"{agents_root}/{DEV}/{folder}", tuple(targets)))
    return found


# --- the cabinet: when a card was closed ---------------------------------------------------------------------------


def parse_ts(value: str) -> Optional[float]:
    try:
        return datetime.strptime(value, TS).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def closed_at(client, card: str) -> Optional[float]:
    """When the card got its current Done or Cancelled: the newest status change of its history, None when that
    change leads elsewhere (the card is back in work) or there is none."""
    before = None
    while True:
        request = {"op": "card.events", "card": card, "limit": EVENTS_PAGE}
        if before is not None:
            request["before"] = before
        answer = client.call(request)
        for event in answer.get("events") or ():
            payload = event.get("payload") or {}
            if event.get("kind") != "card.changed" or not isinstance(payload, dict):
                continue
            after = (payload.get("after") or {}).get("status")
            if after == (payload.get("before") or {}).get("status"):
                continue
            return parse_ts(event.get("ts")) if after in TERMINAL else None
        before = answer.get("next")
        if before is None:
            return None


def closed_cards(client) -> Dict[str, str]:
    found = {}
    for status in TERMINAL:
        for card in client.call({"op": "card.list", "status": status})["cards"]:
            found[card["id"]] = status
    return found


def status_of(client, card: str) -> Optional[str]:
    return (
        (client.call({"op": "card.get", "card": card}) or {}).get("card") or {}
    ).get("status")


# --- the files: never through a link -------------------------------------------------------------------------------


def _plain_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _plain_path(root: str, rel: str) -> bool:
    """Every component from ``root`` down is a directory, none a link."""
    path = root
    if not _plain_dir(path):
        return False
    for part in rel.split("/"):
        path = f"{path}/{part}"
        if not _plain_dir(path):
            return False
    return True


def size_of(path: str) -> int:
    """Bytes under ``path`` (lstat, no link followed, one file system)."""
    try:
        top = os.lstat(path)
    except OSError:
        return 0
    if not stat.S_ISDIR(top.st_mode):
        return top.st_size
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            try:
                info = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if info.st_dev != top.st_dev:
                if name in dirs:
                    dirs.remove(name)
                continue
            if not stat.S_ISDIR(info.st_mode):
                total += info.st_size
    return total


def _mb(size: int) -> str:
    return f"{size / 1048576:.1f} MB"


class Entry(NamedTuple):
    agent: str
    name: str
    path: str


def tmp_entries(agents: Iterable[str], agents_root: str) -> List[Entry]:
    """The entries of every agent's ``work/tmp/cards`` (``work/tmp/chats`` is never looked at)."""
    found = []
    for agent in agents:
        if not _plain_path(f"{agents_root}/{agent}", CARDS_TMP):
            continue
        base = f"{agents_root}/{agent}/{CARDS_TMP}"
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        found.extend(Entry(agent, name, f"{base}/{name}") for name in names)
    return found


def work_entries(
    clones: Sequence[Clone], agents_root: str
) -> Tuple[Dict[str, List[Clone]], List[str]]:
    """dev's ``work/``: card → the clones that have a ``<clone>.<card>`` folder, and the other folders that are
    neither a clone nor ``tmp`` (old clones, worktrees not named by a card)."""
    work = f"{agents_root}/{DEV}/work"
    by_card: Dict[str, List[Clone]] = {}
    other = []
    if not _plain_dir(work):
        return by_card, other
    paths = {c.path for c in clones}
    for name in sorted(os.listdir(work)):
        path = f"{work}/{name}"
        # .claude is the session host's own, never a leftover
        if path in paths or name in ("tmp", ".claude") or not _plain_dir(path):
            continue
        for clone in clones:
            rest = name[len(os.path.basename(clone.path)) + 1 :]
            if name.startswith(
                os.path.basename(clone.path) + "."
            ) and ids.CARD.fullmatch(rest):
                by_card.setdefault(rest, []).append(clone)
                break
        else:
            other.append(path)
    return by_card, other


# --- the root job --------------------------------------------------------------------------------------------------


AsUser = Callable[[str, List[str]], subprocess.CompletedProcess]


def runuser(user: str, argv: List[str]) -> subprocess.CompletedProcess:
    """``argv`` as ``user``: from ``/``, with the user's home and a plain PATH (root's cwd is closed to it)."""
    return subprocess.run(
        [
            "runuser",
            "-u",
            user,
            "--",
            "env",
            "-C",
            "/",
            f"HOME={naming.home(user)}",
            f"PATH={PATH_ENV}",
            "LANG=C.UTF-8",
            *argv,
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )


def read_state(path: str) -> Optional[float]:
    try:
        with open(path, encoding="utf-8") as f:
            return parse_ts(json.load(f).get("first_run"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as exc:
        raise CleanupError(f"{path}: unreadable ({exc.__class__.__name__})") from exc


def write_state(path: str, first: float) -> None:
    temp = path + ".new"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump({"first_run": time.strftime(TS, time.gmtime(first))}, f)
        f.write("\n")
    os.replace(temp, path)


class Context(NamedTuple):
    client: object
    agents: List[str]
    user_of: Callable[[str], str]
    clones: List[Clone]
    as_user: AsUser
    agents_root: str = AGENTS_ROOT
    script: str = SCRIPT


def _branch_cards(ctx: Context, clone: Clone, out) -> Dict[str, int]:
    """card → its number of ``agent/<card>-…`` branches in the clone, listed as dev."""
    proc = ctx.as_user(
        ctx.user_of(DEV), ["/usr/bin/python3", "-I", ctx.script, "branches", clone.path]
    )
    if proc.returncode != 0:
        print(f"kept: {clone.path} — branches not listed: {_last(proc)}", file=out)
        return {}
    found = {}
    for line in proc.stdout.splitlines():
        card, _, count = line.partition(" ")
        if ids.CARD.fullmatch(card) and count.isdigit():
            found[card] = int(count)
    return found


def run_job(
    ctx: Context,
    *,
    now: float,
    first: Optional[float],
    days: int = KEEP_DAYS,
    report: bool = False,
    accumulated: bool = False,
    out=sys.stdout,
) -> int:
    """One run: delete what is due (unless ``report``), then the summary of what accumulated before ``first``.
    ``accumulated`` (the one-time cleanup, KD-9546): no boundary — a card closed before ``first`` is due by the same
    ``days`` — and every folder of dev's ``work/`` that is neither a clone nor a card's worktree is a line of its own
    (``other: <path> — <size>``), for the owner's decision; nothing of those is deleted."""
    boundary = now if first is None else first
    if accumulated:
        boundary = float("-inf")
    closed = closed_cards(ctx.client)
    tmp = tmp_entries(ctx.agents, ctx.agents_root)
    worktree_cards, other_dirs = work_entries(ctx.clones, ctx.agents_root)
    branches = {clone.path: _branch_cards(ctx, clone, out) for clone in ctx.clones}
    candidates = (
        {e.name for e in tmp if ids.CARD.fullmatch(e.name)}
        | set(worktree_cards)
        | {card for found in branches.values() for card in found}
    )
    due, old = set(), set()
    waiting = 0
    for card in sorted(candidates):
        if card not in closed:
            continue
        when = closed_at(ctx.client, card)
        if when is None:
            continue
        if when < boundary:
            old.add(card)
        elif now - when >= days * 86400:
            due.add(card)
        else:
            waiting += 1
    removed = kept = 0
    if not report:
        for card in sorted(
            due
        ):  # the status again right before: a card may have been reopened meanwhile
            if status_of(ctx.client, card) not in TERMINAL:
                due.discard(card)
        for entry in tmp:
            if entry.name not in due:
                continue
            try:
                info = os.lstat(entry.path)
            except OSError:
                continue
            if not stat.S_ISDIR(info.st_mode):
                print(f"kept: {entry.path} — not a plain folder", file=out)
                kept += 1
                continue
            proc = ctx.as_user(
                ctx.user_of(entry.agent),
                ["rm", "-rf", "--one-file-system", "--", entry.path],
            )
            if proc.returncode == 0 and not os.path.lexists(entry.path):
                print(f"removed: {entry.path}", file=out)
                removed += 1
            else:
                print(f"kept: {entry.path} — rm: {_last(proc)}", file=out)
                kept += 1
        for clone in ctx.clones:
            cards = sorted(
                c
                for c in due
                if clone in worktree_cards.get(c, ()) or c in branches[clone.path]
            )
            if not cards:
                continue
            proc = ctx.as_user(
                ctx.user_of(DEV),
                [
                    "/usr/bin/python3",
                    "-I",
                    ctx.script,
                    "git",
                    clone.path,
                    ",".join(clone.targets),
                    *cards,
                ],
            )
            for line in proc.stdout.splitlines():
                print(line, file=out)
                removed += line.startswith("removed: ")
                kept += line.startswith("kept: ")
            if proc.returncode != 0:
                print(f"kept: {clone.path} — {_last(proc)}", file=out)
                kept += 1
    else:  # what a run would take: the rules of git are checked only when it runs
        for entry in tmp:
            if entry.name in due:
                print(f"due: {entry.path}", file=out)
        for card in sorted(due):
            for clone in worktree_cards.get(card, ()):
                print(f"due: worktree {clone.path}.{card}", file=out)
            for clone in ctx.clones:
                if card in branches[clone.path]:
                    print(f"due: {branches[clone.path][card]} branches agent/{card}-… in {clone.path}", file=out)
    if accumulated:
        for path in other_dirs:
            print(f"other: {path} — {_mb(size_of(path))}", file=out)
    # what accumulated before the first run: a summary only
    rows = [
        (
            "tmp of cards closed before the first run",
            [e.path for e in tmp if e.name in old],
        ),
        (
            "tmp not named by a card",
            [e.path for e in tmp if not ids.CARD.fullmatch(e.name)],
        ),
        (
            "dev worktrees of cards closed before the first run",
            [
                f"{c.path}.{card}"
                for card in sorted(old)
                for c in worktree_cards.get(card, ())
            ],
        ),
        (
            "dev folders in work/ that are neither a clone nor a card's worktree",
            other_dirs,
        ),
    ]
    print(
        f"summary: removed {removed}, kept {kept}, cards due later {waiting}"
        + (" (report: nothing deleted)" if report else ""),
        file=out,
    )
    for label, paths in rows:
        print(
            f"accumulated: {label}: {len(paths)}, {_mb(sum(size_of(p) for p in paths))}",
            file=out,
        )
    old_branches = sum(
        n for found in branches.values() for card, n in found.items() if card in old
    )
    print(
        f"accumulated: dev branches of cards closed before the first run: {old_branches}",
        file=out,
    )
    return 0


def remove_other(
    clones: Sequence[Clone], agents_root: str, as_user: AsUser, user_of, out
) -> int:
    """The folders of dev's ``work/`` that are neither a clone, ``tmp``, ``.claude`` nor a card's worktree — the
    ``other:`` lines of ``run --include-accumulated`` the owner decided to delete (KD-9546): as dev, never through a
    link, one file system."""
    removed = kept = 0
    for path in work_entries(clones, agents_root)[1]:
        if not _plain_dir(path):
            print(f"kept: {path} — not a plain folder", file=out)
            kept += 1
            continue
        proc = as_user(user_of(DEV), ["rm", "-rf", "--one-file-system", "--", path])
        if proc.returncode == 0 and not os.path.lexists(path):
            print(f"removed: {path}", file=out)
            removed += 1
        else:
            print(f"kept: {path} — rm: {_last(proc)}", file=out)
            kept += 1
    print(f"summary: removed {removed}, kept {kept}", file=out)
    return 0 if kept == 0 else 1


# --- the command line ----------------------------------------------------------------------------------------------


def _print(outcome: Outcome, out) -> None:
    for line in outcome.removed:
        print(f"removed: {line}", file=out)
    for line in outcome.kept:
        print(f"kept: {line}", file=out)


def _merged(
    argv: List[str], *, repos_path: str, agents_root: str, run: Run, out
) -> int:
    p = argparse.ArgumentParser(
        prog="card_cleanup merged", add_help=False, allow_abbrev=False
    )
    p.add_argument("project")
    p.add_argument("number")
    p.add_argument("sha")
    p.add_argument("--release", action="store_true")
    try:
        a = p.parse_args(argv)
    except SystemExit:
        print("cleanup: usage: merged <project> <N> <sha> [--release]", file=out)
        return 2
    if not SHA_RE.fullmatch(a.sha):
        print("cleanup: the sha is 40 hex", file=out)
        return 2
    clone = next(
        (c for c in load_clones(repos_path, agents_root) if c.project == a.project),
        None,
    )
    if clone is None:
        print(f"cleanup: no project {a.project}", file=out)
        return 1
    fetch = _git(run, clone.path, "fetch", "--quiet", "origin")
    if fetch.returncode != 0:  # older refs only make less look merged: go on
        print(f"kept: {clone.path}: git fetch origin — {_last(fetch)}", file=out)
    card = card_at(run, clone.path, a.sha) or card_of_merge(
        run, clone.path, a.sha, clone.targets
    )
    if card is None:
        print(
            f"cleanup: no card at {a.sha[:7]} in {clone.path} (worktree, agent/ branch or merge title) — "
            "nothing to clean",
            file=out,
        )
        return 0
    _print(clean_git(clone.path, [card], clone.targets, run=run, fetch=False), out)
    return 0


def main(
    argv=None,
    *,
    repos_path: str = REPOS,
    agents_root: str = AGENTS_ROOT,
    state_path: str = STATE,
    run: Run = subprocess.run,
    client=None,
    as_user: AsUser = runuser,
    agents=None,
    user_of=None,
    now: Optional[float] = None,
    out=None,
) -> int:
    out = sys.stdout if out is None else out
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ["merged"]:
            return _merged(
                argv[1:],
                repos_path=repos_path,
                agents_root=agents_root,
                run=run,
                out=out,
            )
        if argv[:1] == ["branches"] and len(argv) == 2:
            for card, found in sorted(card_branches(run, argv[1]).items()):
                print(f"{card} {len(found)}", file=out)
            return 0
        if argv[:1] == ["git"] and len(argv) >= 4:
            clone, targets, cards = argv[1], argv[2].split(","), argv[3:]
            if (
                not clone.startswith(f"{agents_root}/{DEV}/work/")
                or ".." in clone.split("/")
                or not all(BRANCH_RE.fullmatch(t) for t in targets)
            ):
                print(
                    "cleanup: git <clone under dev's work/> <target,…> <card>…",
                    file=out,
                )
                return 2
            _print(clean_git(clone, cards, targets, run=run), out)
            return 0
        if argv == ["remove-other"]:
            if user_of is None:
                from kd import agents as registry

                user_of = registry.user_of
            return remove_other(
                load_clones(repos_path, agents_root), agents_root, as_user, user_of, out
            )
        if argv[:1] == ["run"]:
            from kd.cabinet.client import CabinetError

            p = argparse.ArgumentParser(
                prog="kd-card-cleanup run", add_help=False, allow_abbrev=False
            )
            p.add_argument("--report", action="store_true")
            p.add_argument("--days", type=int, default=KEEP_DAYS)
            p.add_argument("--include-accumulated", action="store_true")
            try:
                a = p.parse_args(argv[1:])
            except SystemExit:
                return 2
            if a.days < 1:
                print("cleanup: --days is 1 or more", file=out)
                return 2
            if client is None:
                from kd.cabinet.client import Client

                client = Client()
            if agents is None or user_of is None:
                from kd import agents as registry

                agents = registry.names() if agents is None else agents
                user_of = registry.user_of if user_of is None else user_of
            now = time.time() if now is None else now
            first = read_state(state_path)
            ctx = Context(
                client,
                list(agents),
                user_of,
                load_clones(repos_path, agents_root),
                as_user,
                agents_root,
            )
            if first is None and not a.report:
                write_state(
                    state_path, now
                )  # the boundary: what closed before it is only reported
                first = now
            try:
                rc = run_job(
                    ctx,
                    now=now,
                    first=first,
                    days=a.days,
                    report=a.report,
                    accumulated=a.include_accumulated,
                    out=out,
                )
            except CabinetError as exc:
                print(f"cleanup: the cabinet: {exc}", file=out)
                return 1
            if a.include_accumulated and not a.report and now - a.days * 86400 < first:
                # every card closed before now - days went through this run's rules: the daily job takes the rest
                write_state(state_path, now - a.days * 86400)
            return rc
    except CleanupError as exc:
        print(f"cleanup: {exc}", file=out)
        return 1
    print(
        "usage: card_cleanup.py merged <project> <N> <sha> [--release] | run [--report] [--days N] "
        "[--include-accumulated] | remove-other",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
