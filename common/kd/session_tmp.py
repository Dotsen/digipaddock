"""A session's own temp folder: nothing Claude Code keeps in its temp folder is shared with another session.

Claude Code 2.1.289 writes the JSON of ``--settings`` into a file of its temp folder named by the settings' hash
(``/tmp/claude-<uid>/claude-settings-<hash>.json``), its sandbox mounts that file into every command, and the file
goes when the session exits. All sessions of an agent run the same settings as one user, so the first of them to exit
took the file from under the others, whose sandboxed commands then failed (KD-9571, the sandbox probe of 03.12.2026).

``python3 -I session_tmp.py <base> <program> [args…]`` (agent-launch, the last step before ``kd.secret_fd``) makes
``<base>/kd-sessions-<uid>/<pid>-<random>`` (0700), names it in ``TMPDIR`` and ``CLAUDE_CODE_TMPDIR`` (the variable
Claude Code itself names its temp folder by in its commands' environment), runs the
program as its child on the same stdin, stdout and stderr, passes it the stop signals and removes the folder when the
child ends, ending the way the child ended. A folder whose session could not remove it (killed after the unit's stop
timeout, a host crash) goes at a later start: older than ``LEFTOVER_AGE`` and its pid no longer running, so a live
session of any age keeps its own. When the folder cannot be made the program runs as before, with one line on
stderr: the shared file is a smaller fault than an agent that does not start.
"""

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

LEFTOVER_AGE = 3600  # seconds; younger leftovers wait for a later start
OWN = re.compile(r"([1-9][0-9]{0,9})-[A-Za-z0-9_]+")
VARIABLES = ("TMPDIR", "CLAUDE_CODE_TMPDIR")
FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT)


def sessions_dir(base, uid=None):
    """``<base>/kd-sessions-<uid>``: made 0700 if missing; refused unless it is a plain directory of ``uid`` that
    nobody else may enter (``/tmp`` is everyone's: another user could have put a link or a folder of theirs there)."""
    uid = os.geteuid() if uid is None else uid
    path = os.path.join(base, f"kd-sessions-{uid}")
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise OSError(f"{path} is not a private folder of uid {uid}")
    return path


def _running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # someone else's process now holds the pid
        return True
    return True


def sweep(parent, now=None, age=LEFTOVER_AGE):
    """Remove the session folders in ``parent`` whose session is gone: older than ``age`` and their pid not running.
    Returns the names removed."""
    now = time.time() if now is None else now
    uid = os.geteuid()
    removed = []
    for name in sorted(os.listdir(parent)):
        match = OWN.fullmatch(name)
        if not match:
            continue
        path = os.path.join(parent, name)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != uid
            or now - info.st_mtime < age
        ):
            continue
        if _running(int(match.group(1))):
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed.append(name)
    return removed


def prepare(base):
    """The new session's own folder under ``base``, after the leftovers of gone sessions are removed."""
    parent = sessions_dir(base)
    sweep(parent)
    return tempfile.mkdtemp(prefix=f"{os.getpid()}-", dir=parent)


def _detach_streams():
    """The child holds stdin and stdout from here: the session's reader sees their end when the child's ends."""
    null = os.open(os.devnull, os.O_RDWR)
    try:
        os.dup2(null, 0)
        os.dup2(null, 1)
    finally:
        os.close(null)


def run(base, argv, env=None):
    """Run ``argv`` in its own temp folder and remove the folder after it; the child's exit status, a negative
    one for a signal (``subprocess``)."""
    env = dict(os.environ if env is None else env)
    # Caught from the start: a stop before the child exists ends the session before it starts, one while the child
    # starts reaches it right after; never a wrapper killed with its child orphaned and its folder left behind.
    started, stops = [], []

    def forward(number, _frame):
        if started:
            started[0].send_signal(number)
        else:
            stops.append(number)

    for each in FORWARDED:
        signal.signal(each, forward)
    try:
        folder = prepare(base)
    except OSError as exc:
        print(
            f"session_tmp: no own temp folder ({exc}) — the session starts on the shared one",
            file=sys.stderr,
        )
        os.execve(argv[0], argv, env)
    for name in VARIABLES:
        env[name] = folder
    if stops:
        shutil.rmtree(folder, ignore_errors=True)
        return -stops[0]
    try:
        child = subprocess.Popen(argv, env=env)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    started.append(child)
    for number in stops:  # came while the child was starting
        child.send_signal(number)
    _detach_streams()
    try:
        return child.wait()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main(argv):
    if len(argv) < 2 or not all(os.path.isabs(each) for each in argv[:2]):
        print(
            "usage: session_tmp.py <base> <program> [args…] (absolute paths)",
            file=sys.stderr,
        )
        return 2
    code = run(argv[0], argv[1:])
    if code < 0:  # end the way the child ended, as an exec would have
        signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
        return 128 - code
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
