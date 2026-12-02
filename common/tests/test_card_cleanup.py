"""KD-9530: what a closed card leaves on the agents' host leaves with it — kd-merge's cleanup of the card's worktree
and branches, and the daily job over every agent's work/tmp/cards (git: real repositories in tmp_path)."""

import io
import json
import os
import shutil
import subprocess
import time

import pytest

from kd import card_cleanup as cc

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("git") is None, reason="git and POSIX links"
)

ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_NOSYSTEM": "1",
}
DAY = 86400
NOW = 1_800_000_000.0


def git(cwd, *args) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV
    ).stdout.strip()


def commit(cwd, name, text="x"):
    (cwd / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", name)
    return git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def host(tmp_path):
    """A host: agents' folders, dev's clone work/Proj of a bare origin, repos.json."""
    root = tmp_path / "agents"
    work = root / "dev" / "work"
    work.mkdir(parents=True)
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    clone = work / "Proj"
    git(work, "clone", "-q", str(origin), "Proj")
    git(clone, "switch", "-q", "-c", "main")
    commit(clone, "README")
    git(clone, "push", "-q", "origin", "main")
    repos = tmp_path / "repos.json"
    repos.write_text(
        json.dumps({"proj": {"repo": "x/proj", "dir": "work/Proj"}}), encoding="utf-8"
    )
    return {"root": root, "work": work, "clone": clone, "repos": repos, "tmp": tmp_path}


def card_tree(host, card, slug="work", merged=True, host_files=True):
    """The card's worktree work/Proj.<card> on agent/<card>-<slug> with one commit; merged — pushed into origin/main."""
    clone = host["clone"]
    git(clone, "fetch", "-q", "origin")
    path = host["work"] / f"Proj.{card}"
    git(
        clone,
        "worktree",
        "add",
        "-q",
        "-b",
        f"agent/{card}-{slug}",
        str(path),
        "origin/main",
    )
    sha = commit(path, f"{card}.txt")
    if merged:
        git(path, "push", "-q", "origin", "HEAD:main")
    if host_files:  # what the session host drops into every directory a session enters
        (path / ".claude").mkdir()
        (path / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")
        (path / ".mcp.json").write_text("{}", encoding="utf-8")
        (path / "docs").mkdir()
        (path / "docs" / "keep.md").write_text("tracked", encoding="utf-8")
        git(path, "add", "docs/keep.md")
        git(path, "commit", "-q", "-m", "docs")
        if merged:
            git(path, "push", "-q", "origin", "HEAD:main")
        (path / "docs" / ".mcp.json").write_text("{}", encoding="utf-8")
        sha = git(path, "rev-parse", "HEAD")
    return path, sha


def branches(clone):
    return git(
        clone, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads/"
    ).splitlines()


def merged(host, sha, *extra):
    out = io.StringIO()
    rc = cc.main(
        ["merged", "proj", "12", sha, *extra],
        repos_path=str(host["repos"]),
        agents_root=str(host["root"]),
        out=out,
    )
    return rc, out.getvalue()


# --- kd-merge: the card of the PR's head -----------------------------------------------------------------------------


def test_merged_removes_the_clean_worktree_and_the_branches_origin_holds(host):
    path, sha = card_tree(host, "KD-5")
    git(
        host["clone"], "branch", "agent/KD-5-earlier", "origin/main~1"
    )  # an earlier PR of the same card, merged
    rc, out = merged(host, sha, "--release")
    assert rc == 0, out
    assert not path.exists()
    assert "removed: worktree " + str(path) in out
    assert branches(host["clone"]) == ["main"]
    assert (
        "removed: branch agent/KD-5-work" in out
        and "removed: branch agent/KD-5-earlier" in out
    )


def test_merged_finds_the_card_by_its_branch_when_it_has_no_worktree(host):
    path, sha = card_tree(host, "KD-5", host_files=False)
    git(host["clone"], "worktree", "remove", str(path))
    rc, out = merged(host, sha)
    assert rc == 0 and branches(host["clone"]) == ["main"], out


def test_merged_keeps_a_worktree_with_untracked_or_changed_files_and_its_branch(host):
    path, sha = card_tree(host, "KD-5")
    (path / "notes.txt").write_text("work in progress", encoding="utf-8")
    rc, out = merged(host, sha)
    assert rc == 0 and path.exists() and (path / "notes.txt").exists()
    assert f"kept: worktree {path} — changes or untracked files: ?? notes.txt" in out
    assert "kept: branch agent/KD-5-work — checked out in a worktree" in out
    (path / "notes.txt").unlink()
    (path / "README").write_text("changed", encoding="utf-8")
    rc, out = merged(host, sha)
    assert path.exists() and "changes or untracked files:  M README" in out


def pr_merge(host, sha, title):
    """What Forgejo's merge leaves in origin/main: a merge commit titled ``<title> (#N)``."""
    clone = host["clone"]
    git(clone, "fetch", "-q", "origin")
    git(clone, "merge", "-q", "--no-ff", "-m", title, sha)
    git(clone, "push", "-q", "origin", "main")


def test_merged_keeps_an_unmerged_branch_and_a_worktree_ahead_of_origin(host):
    path, sha = card_tree(host, "KD-5", merged=False, host_files=False)
    pr_merge(host, sha, "KD-5: cleanup (#12)")
    later = commit(path, "later.txt")  # committed after the PR's head, never pushed
    git(host["clone"], "branch", "agent/KD-5-next", later)
    rc, out = merged(
        host, sha
    )  # the card comes from the merge's title: nothing local is at the head any more
    assert rc == 0 and path.exists()
    assert f"kept: worktree {path} — HEAD {later[:7]} is not in origin/main" in out
    assert "kept: branch agent/KD-5-work — checked out in a worktree" in out
    assert "kept: branch agent/KD-5-next — commits outside origin/main" in out
    assert {"agent/KD-5-next", "agent/KD-5-work"} <= set(branches(host["clone"]))


def test_merged_finds_the_card_by_a_real_merge_commit(host):
    path, sha = card_tree(host, "KD-5", merged=False, host_files=False)
    pr_merge(host, sha, "KD-5: cleanup (#12)")
    rc, out = merged(host, sha)
    assert rc == 0 and not path.exists() and branches(host["clone"]) == ["main"], out


def test_merged_without_a_card_at_the_head_touches_nothing(host):
    path, _ = card_tree(host, "KD-5")
    rc, out = merged(host, "b" * 40)
    assert rc == 0 and path.exists() and "nothing to clean" in out
    assert "agent/KD-5-work" in branches(host["clone"])


def test_merged_leaves_other_cards_alone(host):
    path5, sha5 = card_tree(host, "KD-5")
    path55, _ = card_tree(
        host, "KD-55", host_files=False
    )  # merged too, but not this PR's card
    rc, out = merged(host, sha5)
    assert rc == 0 and not path5.exists() and path55.exists()
    assert "agent/KD-55-work" in branches(host["clone"])


def test_git_removes_a_merged_worktree_with_a_detached_head(host):
    path, sha = card_tree(host, "KD-5", host_files=False)
    git(path, "switch", "-q", "--detach", sha)
    out = io.StringIO()
    rc = cc.main(
        ["git", str(host["clone"]), "main", "KD-5"],
        agents_root=str(host["root"]),
        out=out,
    )
    assert rc == 0 and not path.exists() and branches(host["clone"]) == ["main"], (
        out.getvalue()
    )


def test_git_refuses_a_clone_outside_devs_work(host, tmp_path):
    out = io.StringIO()
    assert (
        cc.main(
            ["git", str(tmp_path), "main", "KD-5"],
            agents_root=str(host["root"]),
            out=out,
        )
        == 2
    )
    assert (
        cc.main(
            ["git", f"{host['work']}/../../x", "main", "KD-5"],
            agents_root=str(host["root"]),
            out=out,
        )
        == 2
    )


def test_names_not_of_the_card_pattern_are_never_touched(host):
    outcome = cc.clean_git(str(host["clone"]), ["KD-5-x", "notes", "../x"], ["main"])
    assert outcome.removed == []


# --- the daily job ---------------------------------------------------------------------------------------------------


def _ts(when: float) -> str:
    return time.strftime(cc.TS, time.gmtime(when))


class Board:
    """The cabinet's answers the job reads: card.list by status, card.events newest first in pages, card.get."""

    def __init__(self):
        self.status = {}
        self.events = {}
        self.now_status = {}

    def card(self, card, *changes):
        """changes: (status, when) in order; the last is the card's status."""
        events, previous = [], "To Do"
        for seq, (status, when) in enumerate(changes, 1):
            events.append(
                {
                    "seq": seq,
                    "ts": _ts(when),
                    "kind": "card.changed",
                    "card": card,
                    "payload": {
                        "before": {"status": previous},
                        "after": {"status": status},
                    },
                }
            )
            events.append(
                {
                    "seq": seq * 1000,
                    "ts": _ts(when),
                    "kind": "message.posted",
                    "card": card,
                    "payload": {},
                }
            )
            previous = status
        self.events[card] = sorted(events, key=lambda e: e["seq"])
        self.status[card] = previous

    def call(self, request):
        op = request["op"]
        if op == "card.list":
            return {
                "cards": [
                    {"id": c, "status": s}
                    for c, s in self.status.items()
                    if s == request["status"]
                ]
            }
        if op == "card.get":
            card = request["card"]
            return {
                "card": {
                    "id": card,
                    "status": self.now_status.get(card, self.status[card]),
                }
            }
        assert op == "card.events" and request["limit"] <= 500
        newest = [
            e
            for e in reversed(self.events[request["card"]])
            if e["seq"] < request.get("before", 2**62)
        ]
        page = newest[: request["limit"]]
        return {
            "events": page,
            "next": page[-1]["seq"] if len(newest) > request["limit"] else None,
        }


def as_user(host, calls):
    def run(user, argv):
        calls.append((user, argv))
        if argv[0] == "rm":
            return subprocess.run(argv, capture_output=True, text=True)
        assert argv[:3] == ["/usr/bin/python3", "-I", cc.SCRIPT], argv
        out = io.StringIO()
        rc = cc.main(argv[3:], agents_root=str(host["root"]), out=out)
        return subprocess.CompletedProcess(argv, rc, out.getvalue(), "")

    return run


def job(host, board, *args, first=NOW - 30 * DAY, agents=("analyst", "dev"), now=NOW):
    state = host["tmp"] / "state.json"
    if first is not None and not state.exists():
        cc.write_state(str(state), first)
    calls, out = [], io.StringIO()
    rc = cc.main(
        ["run", *args],
        repos_path=str(host["repos"]),
        agents_root=str(host["root"]),
        state_path=str(state),
        client=board,
        as_user=as_user(host, calls),
        agents=list(agents),
        user_of=lambda name: f"u-{name}",
        now=now,
        out=out,
    )
    return rc, out.getvalue(), calls


def tmp_dir(host, agent, name, files=("a.txt",)):
    path = host["root"] / agent / "work" / "tmp" / "cards" / name
    path.mkdir(parents=True, exist_ok=True)
    for f in files:
        (path / f).write_text("x" * 1000, encoding="utf-8")
    return path


def test_the_job_removes_tmp_of_every_agent_only_for_cards_closed_long_enough(host):
    board = Board()
    board.card("KD-1", ("In Progress", NOW - 20 * DAY), ("Done", NOW - 8 * DAY))
    board.card("KD-2", ("Done", NOW - 3 * DAY))  # less than 7 days
    board.card(
        "KD-3", ("Done", NOW - 20 * DAY), ("In Progress", NOW - 10 * DAY)
    )  # back in work
    board.card("KD-4", ("Done", NOW - 40 * DAY))  # closed before the first run
    board.card("KD-5", ("Cancelled", NOW - 7 * DAY))
    board.card(
        "KD-7",
        ("Done", NOW - 20 * DAY),
        ("In Progress", NOW - 9 * DAY),
        ("Done", NOW - 2 * DAY),
    )
    paths = {
        (a, c): tmp_dir(host, a, c)
        for a in ("analyst", "dev")
        for c in ("KD-1", "KD-2", "KD-3", "KD-4", "KD-5", "KD-7")
    }
    odd = tmp_dir(host, "dev", "notes-x")
    chat = host["root"] / "dev" / "work" / "tmp" / "chats" / "123"
    chat.mkdir(parents=True)
    open_card = tmp_dir(host, "dev", "KD-9")  # not on the closed lists at all
    rc, out, calls = job(host, board)
    assert rc == 0, out
    gone = {k for k, p in paths.items() if not p.exists()}
    assert gone == {
        ("analyst", "KD-1"),
        ("dev", "KD-1"),
        ("analyst", "KD-5"),
        ("dev", "KD-5"),
    }, out
    assert odd.exists() and chat.exists() and open_card.exists()
    assert (
        "u-analyst",
        ["rm", "-rf", "--one-file-system", "--", str(paths[("analyst", "KD-1")])],
    ) in calls
    assert "summary: removed 4, kept 0, cards due later 2" in out  # KD-2 and KD-7
    assert "accumulated: tmp of cards closed before the first run: 2, 0.0 MB" in out
    assert "accumulated: tmp not named by a card: 1, 0.0 MB" in out


def test_the_job_never_follows_a_link(host, tmp_path):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))
    board.card("KD-6", ("Done", NOW - 9 * DAY))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep", encoding="utf-8")
    inside = tmp_dir(host, "dev", "KD-1")
    (inside / "link").symlink_to(outside)
    (inside / "file-link").symlink_to(outside / "precious.txt")
    cards = host["root"] / "dev" / "work" / "tmp" / "cards"
    (cards / "KD-6").symlink_to(outside)
    rc, out, _ = job(host, board)
    assert rc == 0 and not inside.exists()
    assert (outside / "precious.txt").read_text(encoding="utf-8") == "keep"
    assert (
        cards / "KD-6"
    ).is_symlink() and f"kept: {cards / 'KD-6'} — not a plain folder" in out


def test_the_job_skips_an_agent_whose_tmp_is_a_link(host, tmp_path):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))
    elsewhere = tmp_path / "elsewhere" / "cards"
    target = elsewhere / "KD-1"
    target.mkdir(parents=True)
    (host["root"] / "analyst" / "work").mkdir(parents=True)
    (host["root"] / "analyst" / "work" / "tmp").symlink_to(elsewhere.parent)
    rc, out, _ = job(host, board)
    assert rc == 0 and target.exists()


def test_the_job_checks_the_status_again_before_deleting(host):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))
    board.now_status["KD-1"] = (
        "In Progress"  # reopened between the list and the deletion
    )
    path = tmp_dir(host, "dev", "KD-1")
    rc, out, _ = job(host, board)
    assert rc == 0 and path.exists()


def test_the_first_run_sets_the_boundary_and_deletes_nothing_closed_before_it(host):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))
    path = tmp_dir(host, "dev", "KD-1")
    rc, out, _ = job(host, board, first=None)
    assert rc == 0 and path.exists()
    assert json.loads((host["tmp"] / "state.json").read_text(encoding="utf-8")) == {
        "first_run": _ts(NOW)
    }
    assert "accumulated: tmp of cards closed before the first run: 1" in out


def test_the_job_removes_devs_worktree_and_branches_of_a_closed_card(host):
    board = Board()
    board.card("KD-1", ("Done", NOW - 8 * DAY))
    board.card("KD-2", ("Done", NOW - 8 * DAY))
    board.card("KD-3", ("Done", NOW - 2 * DAY))
    path1, sha1 = card_tree(host, "KD-1")
    git(path1, "switch", "-q", "--detach", sha1)
    path2, _ = card_tree(host, "KD-2", merged=False, host_files=False)
    path3, _ = card_tree(host, "KD-3", host_files=False)
    rc, out, calls = job(host, board)
    assert rc == 0, out
    assert not path1.exists() and path2.exists() and path3.exists()
    assert set(branches(host["clone"])) == {
        "main",
        "agent/KD-2-work",
        "agent/KD-3-work",
    }
    assert f"kept: worktree {path2} — HEAD" in out
    assert (
        "u-dev",
        [
            "/usr/bin/python3",
            "-I",
            cc.SCRIPT,
            "git",
            str(host["clone"]),
            "main",
            "KD-1",
            "KD-2",
        ],
    ) in calls


def test_report_deletes_nothing_and_counts_what_accumulated(host):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))
    board.card("KD-4", ("Done", NOW - 40 * DAY))
    paths = [
        tmp_dir(host, "dev", "KD-1"),
        tmp_dir(host, "analyst", "KD-4", files=("a", "b")),
    ]
    tree, _ = card_tree(host, "KD-4", host_files=False)
    old = host["work"] / "OldClone.scratch"
    old.mkdir()
    (old / "f").write_text("y" * 2048, encoding="utf-8")
    rc, out, calls = job(host, board, "--report")
    assert rc == 0 and all(p.exists() for p in paths) and tree.exists()
    assert not any(argv[0] == "rm" or argv[3] == "git" for _, argv in calls)
    assert "(report: nothing deleted)" in out
    assert "accumulated: tmp of cards closed before the first run: 1, 0.0 MB" in out
    assert "accumulated: dev worktrees of cards closed before the first run: 1," in out
    assert (
        "accumulated: dev folders in work/ that are neither a clone nor a card's worktree: 1, 0.0 MB"
        in out
    )
    assert "accumulated: dev branches of cards closed before the first run: 1" in out


def test_report_before_the_first_run_writes_no_state(host):
    board = Board()
    rc, out, _ = job(host, board, "--report", first=None)
    assert rc == 0 and not (host["tmp"] / "state.json").exists()


# --- KD-9546: the one-time cleanup of what accumulated before the first run ------------------------------------------


def test_include_accumulated_removes_what_closed_before_the_first_run(host):
    board = Board()
    board.card("KD-1", ("Done", NOW - 9 * DAY))  # after the boundary: due as every day
    board.card("KD-4", ("Done", NOW - 40 * DAY))  # before the boundary
    board.card("KD-6", ("Cancelled", NOW - 35 * DAY))  # before it, a worktree with changes
    board.card("KD-8", ("Done", NOW - 50 * DAY), ("In Progress", NOW - 1 * DAY))  # back in work
    paths = [tmp_dir(host, a, c) for a in ("analyst", "dev") for c in ("KD-1", "KD-4", "KD-6")]
    open_tmp = tmp_dir(host, "dev", "KD-8")
    tree4, _ = card_tree(host, "KD-4")
    tree6, _ = card_tree(host, "KD-6", host_files=False)
    (tree6 / "draft.txt").write_text("mine", encoding="utf-8")
    other = host["work"] / "OldClone"
    other.mkdir()
    (other / "f").write_text("y" * 2048, encoding="utf-8")
    rc, out, calls = job(host, board, "--include-accumulated")
    assert rc == 0, out
    assert not any(p.exists() for p in paths), out
    assert open_tmp.exists() and not tree4.exists() and tree6.exists() and other.exists()
    assert set(branches(host["clone"])) == {"main", "agent/KD-6-work"}
    assert f"kept: worktree {tree6} — changes or untracked files: ?? draft.txt" in out
    assert f"other: {other} — 0.0 MB" in out
    assert "summary: removed 8, kept 2" in out, out  # 6 tmp, a worktree and its branch; the tree and its branch


def test_include_accumulated_moves_the_boundary_to_what_it_covered(host):
    """A card closed before the first run but less than N days ago is not due yet: the boundary goes back to
    now - N days, so the daily job takes it when its days are up."""
    board = Board()
    board.card("KD-5", ("Done", NOW - 4 * DAY))
    path = tmp_dir(host, "dev", "KD-5")
    rc, out, _ = job(host, board, "--include-accumulated", first=NOW - 2 * DAY)
    assert rc == 0 and path.exists()
    assert "cards due later 1" in out
    state = json.loads((host["tmp"] / "state.json").read_text(encoding="utf-8"))
    assert state == {"first_run": _ts(NOW - 7 * DAY)}
    rc, out, _ = job(host, board, now=NOW + 3 * DAY)
    assert rc == 0 and not path.exists(), out


def test_include_accumulated_never_moves_the_boundary_forward(host):
    board = Board()
    rc, out, _ = job(host, board, "--include-accumulated", first=NOW - 30 * DAY)
    assert rc == 0
    state = json.loads((host["tmp"] / "state.json").read_text(encoding="utf-8"))
    assert state == {"first_run": _ts(NOW - 30 * DAY)}


def test_include_accumulated_with_report_deletes_nothing_and_lists_it(host):
    board = Board()
    board.card("KD-4", ("Done", NOW - 40 * DAY))
    path = tmp_dir(host, "dev", "KD-4")
    tree, _ = card_tree(host, "KD-4")
    other = host["work"] / "OldClone"
    other.mkdir()
    rc, out, calls = job(host, board, "--report", "--include-accumulated")
    assert rc == 0 and path.exists() and tree.exists()
    assert not any(argv[0] == "rm" or argv[3] == "git" for _, argv in calls)
    assert f"due: {path}" in out and f"due: worktree {tree}" in out
    assert f"other: {other} — 0.0 MB" in out
    state = json.loads((host["tmp"] / "state.json").read_text(encoding="utf-8"))
    assert state == {"first_run": _ts(NOW - 30 * DAY)}


def test_the_session_hosts_claude_folder_is_not_an_other_folder(host):
    board = Board()
    (host["work"] / ".claude").mkdir()
    cache = host["work"] / ".cache"  # a tool's cache is listed: the owner decides on it
    cache.mkdir()
    rc, out, _ = job(host, board, "--report", "--include-accumulated")
    assert rc == 0 and "other: " in out and ".claude" not in out
    assert f"other: {cache} — 0.0 MB" in out
    assert "accumulated: dev folders in work/ that are neither a clone nor a card's worktree: 1," in out


def remove_other(host, user_of=lambda name: f"u-{name}"):
    calls, out = [], io.StringIO()
    rc = cc.main(
        ["remove-other"],
        repos_path=str(host["repos"]),
        agents_root=str(host["root"]),
        as_user=as_user(host, calls),
        user_of=user_of,
        out=out,
    )
    return rc, out.getvalue(), calls


def test_remove_other_deletes_the_folders_that_are_neither_a_clone_nor_a_cards_worktree(host, tmp_path):
    old = host["work"] / "OldClone.scratch-1"
    (old / "src").mkdir(parents=True)
    (old / "src" / "f").write_text("x", encoding="utf-8")
    cache = host["work"] / ".cache"
    cache.mkdir()
    claude = host["work"] / ".claude"
    claude.mkdir()
    tree, _ = card_tree(host, "KD-4")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep", encoding="utf-8")
    (host["work"] / "Linked").symlink_to(outside)
    tmp = host["work"] / "tmp" / "cards" / "KD-4"
    tmp.mkdir(parents=True)
    rc, out, calls = remove_other(host)
    assert rc == 0, out
    assert not old.exists() and not cache.exists()
    assert claude.exists() and tree.exists() and tmp.exists() and host["clone"].exists()
    assert (host["work"] / "Linked").is_symlink() and (outside / "precious.txt").exists()
    assert f"removed: {old}" in out and f"removed: {cache}" in out
    assert ("u-dev", ["rm", "-rf", "--one-file-system", "--", str(old)]) in calls
    assert all(user == "u-dev" for user, _ in calls)


def test_the_catalog_runs_the_one_time_cleanup_through_its_setup_script():
    from pathlib import Path

    from kd import factory_ops

    repo = Path(__file__).resolve().parents[2]
    catalog = factory_ops.load_catalog(str(repo / "common" / "coordination" / "factory.json"))
    script = "common/install/card_cleanup_setup.sh"
    assert catalog.mode("card-cleanup", "accumulated").run == (script, "accumulated")
    assert catalog.mode("card-cleanup", "report").run == (script, "report")
    assert catalog.mode("card-cleanup", "other").run == (script, "other")
    assert os.access(repo / script, os.X_OK)
    text = (repo / script).read_text(encoding="utf-8")
    assert "run --include-accumulated" in text and "run --report --include-accumulated" in text
    assert "kd-card-cleanup\" remove-other" in text


def test_closed_at_reads_older_pages():
    board = Board()
    changes = [("Done", NOW - 9 * DAY)]
    board.card("KD-1", *changes)
    board.events["KD-1"] += [
        {
            "seq": 10_000 + i,
            "ts": _ts(NOW),
            "kind": "message.posted",
            "card": "KD-1",
            "payload": {},
        }
        for i in range(120)
    ]
    assert cc.closed_at(board, "KD-1") == pytest.approx(NOW - 9 * DAY, abs=1)
