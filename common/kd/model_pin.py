"""The revision a Hugging Face cache holds of a model, and the pin of it (KD-9627).

    python3 -I model_pin.py list <cache>                  -> "<repo> <revision>" for every model of the cache
    python3 -I model_pin.py show <cache> <repo>           -> the commit the cache's main of <repo> names
    python3 -I model_pin.py check <cache> <repo> <rev>    -> exit 1 with the reason unless <repo> loads as <rev>
    python3 -I model_pin.py pin <cache> <repo> <rev>      -> the cache's main points at the snapshot <rev>

A cache keeps a model under ``models--<org>--<name>/``: ``snapshots/<commit>/`` holds the files of each revision
downloaded, ``refs/main`` the commit ``main`` was when it was last resolved. A load without a revision and without
network (``HF_HUB_OFFLINE=1``) takes the snapshot ``refs/main`` names: pinned to the commit of ``versions.json``, that is
the pinned revision. Stdlib only; run by the user who owns the cache (the installers use runuser), it follows no link
it writes through.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

REVISION_RE = re.compile(r"[0-9a-f]{40}")
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")


class PinError(ValueError):
    pass


def folder(cache: Path, repo: str) -> Path:
    if not REPO_RE.fullmatch(repo) or ".." in repo:
        raise PinError(f"not a model repository: {repo!r}")
    return cache / ("models--" + repo.replace("/", "--"))


def revision(cache: Path, repo: str) -> str:
    """The commit the cache's main of ``repo`` names."""
    ref = folder(cache, repo) / "refs" / "main"
    try:
        text = ref.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        raise PinError(f"{repo}: no {ref} — the model is not in the cache") from None
    if not REVISION_RE.fullmatch(text):
        raise PinError(f"{repo}: {ref} is not a commit")
    return text


def listed(cache: Path) -> list[tuple[str, str]]:
    """Every model of the cache with its main's commit, by repository."""
    out = []
    for entry in sorted(cache.glob("models--*--*")):
        repo = entry.name[len("models--") :].replace("--", "/", 1)
        out.append((repo, revision(cache, repo)))
    if not out:
        raise PinError(f"no model in {cache}")
    return out


def check(cache: Path, repo: str, rev: str) -> None:
    """``repo`` loads offline as ``rev``: main names it and its snapshot is there."""
    if not REVISION_RE.fullmatch(rev):
        raise PinError(f"{repo}: the pinned revision {rev!r} is not a commit (40 hex)")
    have = revision(cache, repo)
    if have != rev:
        raise PinError(
            f"{repo}: the cache loads {have}, the version catalog pins {rev}"
        )
    if not (folder(cache, repo) / "snapshots" / rev).is_dir():
        raise PinError(f"{repo}: no snapshot {rev} in the cache")


def pin(cache: Path, repo: str, rev: str) -> None:
    """main of ``repo`` names ``rev``, whose snapshot is downloaded already; written whole, never through a link."""
    if not REVISION_RE.fullmatch(rev):
        raise PinError(f"{repo}: the pinned revision {rev!r} is not a commit (40 hex)")
    model = folder(cache, repo)
    if not (model / "snapshots" / rev).is_dir():
        raise PinError(
            f"{repo}: no snapshot {rev} in the cache — download that revision first"
        )
    refs = model / "refs"
    if refs.is_symlink() or (refs.exists() and not refs.is_dir()):
        raise PinError(f"{refs}: not a folder")
    refs.mkdir(exist_ok=True)
    tmp = refs / ".main.kd-pin"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(rev)
    os.replace(tmp, refs / "main")


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 2 and argv[0] == "list":
            for repo, rev in listed(Path(argv[1])):
                print(f"{repo} {rev}")
            return 0
        if len(argv) == 3 and argv[0] == "show":
            print(revision(Path(argv[1]), argv[2]))
            return 0
        if len(argv) == 4 and argv[0] in ("check", "pin"):
            (check if argv[0] == "check" else pin)(Path(argv[1]), argv[2], argv[3])
            return 0
    except (OSError, PinError) as exc:
        print(f"model_pin: {exc}", file=sys.stderr)
        return 1
    print(
        "usage: model_pin.py list <cache> | show <cache> <repo> | check|pin <cache> <repo> <revision>",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
