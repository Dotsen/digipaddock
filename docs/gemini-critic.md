# Gemini as a council critic: the Antigravity CLI

A council's critic may be a Gemini model of a Google AI subscription, run by Google's Antigravity CLI (`agy`)
instead of Claude Code. This page covers the install, the login and the critic's run in a council.

**Terms.** Google states that running `agy -p` from third-party agents and job queues on a consumer subscription is
not supported. A deployment that uses it does so with a separate Google account of its own, accepting that Google may
restrict that account; nothing else of the deployment depends on it.

## Install

`common/install/agy_setup.sh install|check`, as root — the component `agy` of `install.json` (`bootstrap.sh
components`) or of the factory's catalog (`kd-factory`, component `agy`, under a signed plan):

- The vendor's release archive of the version pinned in `common/install/versions.json` (`agy`, the
  `<version>-<build>` of the vendor's bucket) for this machine's architecture is downloaded and checked against the
  sha512 pinned there (`agy_sha512_amd64`, `agy_sha512_arm64`) before anything is taken from it. Its one member
  `antigravity` becomes `/opt/digipaddock-agy/agy` (root:root 0755, in a root-owned folder outside every home); the
  checked archive stays beside it as `agy.tar.gz`. Root never runs what it downloaded, nor the vendor's install
  script.
- `kd-agy` is linked into `/usr/local/bin`.
- `check` changes nothing: the folder, the archive of the pinned sha512, the binary that is the archive's member,
  the link; exit 1 with a line per problem.

agy updates itself into the user's home; that never changes the root-owned binary, and `kd-agy` turns the update
off (`AGY_CLI_DISABLE_AUTO_UPDATE=true`). A new version is a new pin in `versions.json` and `agy_setup.sh install`.

## Login and probe

The critics of a brief's council run as the analyst's user, those of a pull request's council as the developer's
(`kd.cabinet.councils.POOLS`). Each of these users signs in to Google once, as root at a terminal:

```bash
kd-agy login analyst    # agy as the analyst's user: open the link it prints elsewhere, paste the code back
kd-agy probe analyst    # then check that it answers without a terminal
kd-agy login dev
kd-agy probe dev
```

`kd-agy login <agent>` starts agy as that user with a clean environment (its `HOME`, `PATH=/usr/bin:/bin`, the
self-update off) from an empty directory; leave agy once signed in. The login stays with the user: it cannot be
copied to another one.

`kd-agy probe <agent>` runs what a critic will need, as that user, with stdin from `/dev/null` and in a session of
its own (no terminal): `agy --version`, `agy models` (the slugs a council model may name), then one
`agy -p <prompt> --output-format json`. It prints agy's status, response, error and usage, the last lines of its
stderr, and the names — never the contents — under the user's `~/.gemini`. Exit 0 when agy answered `SUCCESS` with a
response, 1 otherwise (no login, an expired one, a locked keyring, a quota, a timeout after 300 s), 2 usage or an
agent no council runs as.

## What agent sessions see

agy keeps its settings and state under the user's `~/.gemini`. Agent sessions are denied it as they are the Claude
login and the SSH keys (`kd.policy`: `HOME_READ_DENY`, `HOME_EDIT_DENY` and the sandbox's `denyRead`/`denyWrite`),
so a session can neither read the Google login nor change the settings a critic runs with.

## The model in the cabinet

`common/coordination/gemini-models.json` is the catalog of the Gemini models a council may name: a reference
`gemini:<name>`, the slug `agy --model` takes (one of `agy models`) and a title. It holds one model, `gemini:pro` — the
strongest of the Pro line `agy models` lists. The cabinet's model list (`/api/models`, Settings → Models) shows it as
a builtin row after the Claude subscription's: never changed, switched off or deleted, and not probed from there
(`403 model_probe_agy` — `kd-agy probe` is its probe). Its `key` says whether `/opt/digipaddock-agy/agy` is there.

A Gemini model is a critic only. A brief's or a code council of a card or a project may name it among its critics;
a card's or a project's own model may not (`model … is a council critic only`), and the model pickers do not offer
it. A worker job that would write runs on Claude Code only: `kd.worker_runner` refuses a Gemini job whose definition
writes (`a Gemini critic writes nothing`).

## A critic's run

The worker runner (`kd.worker_runner`, `kd.agy_job`) prepares the slot as for any critic — the same system text,
task and `inputs/` — and then, instead of Claude Code:

1. checks root's `/opt/digipaddock-agy/agy` (`agy: …; agy_setup.sh install`) and the user's login file by its
   metadata only, never opening it (`login of <agent>: agy: …: missing — root signs in: kd-agy login <agent>`, not a
   file, not the user's, open to others, empty);
2. rewrites what agy reads from the user's home before every job, so nothing the home holds steers the critic:
   - `~/.gemini/antigravity-cli/settings.json` — the permissions below and no access outside the workspace;
   - `~/.gemini/config/mcp_config.json` — no MCP server;
   - `~/.gemini/GEMINI.md` and `~/.gemini/config/hooks.json` are removed (a link itself, never its target);
3. runs `agy -p <prompt> --output-format json --model <slug> --disable-slash-commands` as the user, in the slot's
   `work/`, with stdin from `/dev/null`, in a session of its own (no terminal), the job's timeout, and an environment
   of its own: `HOME`, `PATH=/usr/bin:/bin`, git held to the slot (`GIT_CEILING_DIRECTORIES`, no system config), the
   self-update off — no credential of any kind. A brief's critic (the analyst's) also gets
   `--add-dir /srv/digipaddock-repos`, the host's read-only repository copies; a code critic reads its pull request
   in `work/repo`.

agy has no system prompt flag: the prompt is the system text, a note on agy's tools (it may read, run only
`git diff|log|show`, and cannot write, browse or use MCP), `---`, then the task — at most 120 KiB.

**agy's permissions.** Allowed: `command(git diff)`, `command(git log)`, `command(git show)`. Denied: `write_file(*)`,
`read_url(*)`, `execute_url(*)`, `download_url(*)`, `mcp(*)`, and any command with `--output`, `--ext-diff`,
`--textconv`, `-c ` or a shell construct (`;`, `&`, `|`, `<`, `>`, a backquote, `$`, a bracket). Deny wins over allow; in print mode agy
skips a refused action and goes on.

**The effort.** agy takes no effort flag: the effort is part of the slug (`gemini-4-hydrogen-low|medium|high|xhigh`).
The card's or council's effort replaces the catalog slug's suffix (`max` is `xhigh`); without one the catalog's slug
runs as it is.

**The result.** agy's one JSON envelope (`status`, `response`, `error`, `num_turns`, `usage`) becomes the result the
rest of the runner reads: the response is the critic's answer, its final JSON block parsed as for any critic
(`kd.worker_result`). The usage goes to the ledger under `gemini:pro` as a job, thinking tokens counted as output, at
cost 0: the subscription has no price row.

**Failures.** The job ends `failed` with a reason and the council's round goes on without that critic:

| What happened | The job's reason |
|---|---|
| no agy at `/opt/digipaddock-agy` | `agy: … ; agy_setup.sh install` |
| no login file, a bad one | `login of <agent>: agy: …` |
| agy refused the login (expired, revoked) | `auth_failed: agy: … — root signs in again: kd-agy login <agent>` |
| the subscription's quota | `quota: agy: …` |
| no answer within the job's timeout | killed, `timeout` |
| no JSON envelope, another error status | the record's own reason |
