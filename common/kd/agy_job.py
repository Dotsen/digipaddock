"""A council's Gemini critic as a worker job: the Antigravity CLI instead of Claude Code (KD-9502).

The runner (``kd.worker_runner``) prepares the slot as for any job and, for a job whose model is of the kind
``agy`` (``kd.llm_models.gemini_spec``), runs ``agy -p`` as the pool's user, in the slot's ``work/``, with stdin
from ``/dev/null`` and no terminal, ``--output-format json``. What this module adds:

- ``login_problems`` — the user's Google login of agy by metadata only (the token file is never opened): missing,
  not a file, not the user's, open to others or empty. root signs in once per user: ``kd-agy login <agent>``.
- ``prepare_home`` — what agy reads from the user's home is the runner's, rewritten before every job: its settings
  (``SETTINGS``: the permissions below), no MCP server (``MCP``), no global context file or hooks (``DROPPED``). The
  login stays as it is. Agent sessions are denied ``~/.gemini`` (``kd.policy``), so only agy and root write there.
- ``settings`` — agy's permissions: no writing, no web, no MCP; of commands only ``git diff``, ``git log`` and ``git
  show`` (a code critic reads the pull request in ``repo/``), none with an output file, an external diff or a shell
  construct. agy soft-denies anything else in print mode: the run goes on without it.
- ``prompt`` — agy has no system prompt flag: the system text, a note on agy's tools, then the task, in one prompt.
- ``result_event`` — agy's JSON envelope as the stream-json ``result`` event the rest of the runner reads
  (``kd.worker_result``): the response, an error, the usage under the model's reference at no cost.
- ``failure`` — why a run failed, in the job's reason: ``auth_failed: …`` (no login, an expired one), ``quota: …``
  (the subscription's quota), or ``""``.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Mapping, Optional

from kd import agy, naming

TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token"
SETTINGS = ".gemini/antigravity-cli/settings.json"
MCP = ".gemini/config/mcp_config.json"
DROPPED = (
    ".gemini/GEMINI.md",
    ".gemini/config/hooks.json",
)  # the user's global context and hooks
DIRS = (".gemini", ".gemini/antigravity-cli", ".gemini/config")
COMMANDS = ("git diff", "git log", "git show")
# a command agy may otherwise match by its prefix: an output file, an external program of git's, a shell construct
DENIED_COMMANDS = (
    "regex:.*--output.*",
    "regex:.*--ext-diff.*",
    "regex:.*--textconv.*",
    "regex:.*-c .*",
    "regex:.*[;&|<>`$(){}].*",
)
PROMPT_MAX = 120 * 1024  # one argv string: Linux takes up to 128 KiB
TOOLS_NOTE = """

## Your tools in this run

You run in the Antigravity CLI, not in Claude Code. You can read the files of your working folder (`inputs/`, and
`repo/` when there is one){repos}. The only commands you may run are `git diff`, `git log` and `git show` inside
`repo/`. You cannot write or edit files, open web pages or use MCP tools; a refused action is not an error — go on
without it. Your answer is your last message: end it with the final JSON block your instructions describe.
"""
_AUTH = (
    "authentication required",
    "authentication failed",
    "please sign in",
    "not signed in",
    "keyring",
)
_QUOTA = ("resource_exhausted", "quota", "rate limit")


def login_problems(
    home: str, uid: int, agent: str, *, look: Callable[[str], Any]
) -> list[str]:
    """Metadata of the user's agy login (``look`` is an lstat: ``kd.worker_slots.probe``); empty when it is there."""
    path = f"{home}/{TOKEN}"
    entry = look(path)
    if entry is None:
        return [
            f"agy: {path}: missing — root signs in: {naming.command('kd-agy')} login {agent}"
        ]
    if entry.kind != "file":
        return [f"agy: {path}: not a regular file"]
    found = []
    if entry.uid != uid:
        found.append(f"agy: {path}: not owned by {agent}")
    if entry.mode & 0o077:
        found.append(f"agy: {path}: open to others (mode {entry.mode:o})")
    if entry.size == 0:
        found.append(f"agy: {path}: empty")
    return found


def settings() -> dict:
    """agy's settings for a critic: its permissions, and nothing outside the workspace but what ``--add-dir`` adds."""
    return {
        "permissions": {
            "allow": [f"command({c})" for c in COMMANDS],
            "ask": [],
            "deny": [
                *(f"command({c})" for c in DENIED_COMMANDS),
                "write_file(*)",
                "read_url(*)",
                "execute_url(*)",
                "download_url(*)",
                "mcp(*)",
            ],
        },
        "allowNonWorkspaceAccess": False,
    }


def prepare_home(
    home: str,
    uid: int,
    gid: int,
    *,
    ensure: Callable[[str, int, int], None],
    write: Callable[[str, bytes, int, int, int], None],
    unlink: Callable[[str], None],
    exists: Callable[[str], bool] = os.path.lexists,
) -> None:
    """The user's agy settings and MCP list rewritten, the global context file and hooks removed (never followed:
    ``ensure`` and ``write`` open each folder without links, ``unlink`` removes a link itself)."""
    for name in DIRS:
        ensure(f"{home}/{name}", uid, gid)
    write(f"{home}/{SETTINGS}", _json(settings()), 0o600, uid, gid)
    write(f"{home}/{MCP}", _json({"mcpServers": {}}), 0o600, uid, gid)
    for name in DROPPED:
        if exists(f"{home}/{name}"):
            unlink(f"{home}/{name}")


def _json(data: Mapping) -> bytes:
    return json.dumps(data, indent=2, sort_keys=True).encode() + b"\n"


def prompt(system: str, task: str, *, reads_repos: bool) -> str:
    """The one prompt of ``agy -p``: the system text, the note on agy's tools, the task; ValueError past an argv's
    limit."""
    repos = (
        " and the host's read-only repository copies under `/srv/digipaddock-repos`"
        if reads_repos
        else ""
    )
    text = f"{system.rstrip()}\n{TOOLS_NOTE.format(repos=repos)}\n---\n\n{task}"
    if len(text.encode("utf-8")) > PROMPT_MAX:
        raise ValueError(f"the critic's prompt is over {PROMPT_MAX // 1024} KiB")
    return text


def argv(
    text: str, model: str, *, add_dirs: tuple = (), binary: str = agy.BIN
) -> list[str]:
    out = [
        binary,
        "-p",
        text,
        "--output-format",
        "json",
        "--model",
        model,
        "--disable-slash-commands",
    ]
    for folder in add_dirs:
        out += ["--add-dir", folder]
    return out


def envelope(stdout: bytes) -> Optional[dict]:
    """agy's JSON envelope from its stdout, or None."""
    try:
        data = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _int(value: Any) -> int:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else 0
    )


def result_event(found: Optional[Mapping], ref: str) -> Optional[dict]:
    """The stream-json ``result`` event of the envelope: ``result`` its response, ``is_error`` unless the status is
    ``SUCCESS``, ``modelUsage`` under ``ref`` at no cost (thinking counts as output); None without an envelope."""
    if not isinstance(found, Mapping):
        return None
    status = found.get("status") if isinstance(found.get("status"), str) else ""
    used = found.get("usage") if isinstance(found.get("usage"), Mapping) else {}
    tokens_in, cache_read = (
        _int(used.get("input_tokens")),
        _int(used.get("cache_read_tokens")),
    )
    tokens_out = _int(used.get("output_tokens")) + _int(used.get("thinking_tokens"))
    ok = status == "SUCCESS"
    return {
        "type": "result",
        "subtype": "success" if ok else f"agy_{(status or 'unknown').lower()}"[:60],
        "is_error": not ok,
        "result": found.get("response")
        if isinstance(found.get("response"), str)
        else "",
        "num_turns": _int(found.get("num_turns")),
        "usage": {
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "cache_read_input_tokens": cache_read,
        },
        "modelUsage": {
            ref: {
                "inputTokens": tokens_in,
                "outputTokens": tokens_out,
                "cacheReadInputTokens": cache_read,
                "cacheCreationInputTokens": 0,
                "costUSD": 0,
            }
        },
        "total_cost_usd": 0,
    }


def failure(
    found: Optional[Mapping], stderr: str, exit_code: Optional[int], agent: str
) -> str:
    """The job's reason for a run that did not succeed: ``auth_failed: agy …``, ``quota: agy …`` or ``""``
    (the rest is the record's own: an error status, no envelope)."""
    error = str(found.get("error") or "") if isinstance(found, Mapping) else ""
    if (
        isinstance(found, Mapping)
        and found.get("status") == "SUCCESS"
        and exit_code == 0
    ):
        return ""
    lines = stderr.strip().splitlines()
    said = (error or (lines[-1] if lines else "") or f"exit {exit_code}").strip()[:200]
    words = f"{error}\n{stderr}".lower()
    if any(w in words for w in _QUOTA):
        return f"quota: agy: {said}"
    if any(w in words for w in _AUTH):
        return f"auth_failed: agy: {said} — root signs in again: {naming.command('kd-agy')} login {agent}"
    return ""
