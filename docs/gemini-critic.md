# Gemini as a council critic: the Antigravity CLI

A council's critic may be a Gemini model of a Google AI subscription, run by Google's Antigravity CLI (`agy`)
instead of Claude Code. This page covers the install and the login; the critic's run in the council comes with its
own change.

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
