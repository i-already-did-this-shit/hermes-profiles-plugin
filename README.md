# hermes-profiles

Move Hermes profiles between machines through a git source you declare. A profile travels as a
**distribution** — the shape Hermes' own installer reads (`distribution.yaml`, `SOUL.md`,
`config.yaml`, `skills/`, `cron/jobs.json`, `hooks/`, `agents/`) — **plus `memories/`**, which that
installer refuses to touch and this tool places after it runs, keeping a backup of what was there.

It is a command line tool, not a plugin: it runs **outside** any profile, which is where installing
and inspecting a machine belongs. Inside a profile, nothing of it runs.

## Install

```bash
git clone https://github.com/i-already-did-this-shit/hermes-profiles-plugin
cd hermes-profiles-plugin
./bin/hermes-profiles install --source <git-url> [--branch main]
```

That finds `hermes`, registers the source, imports every profile it holds, copies the command to
where CLIs live on this OS (`$XDG_BIN_HOME`, else `~/.local/bin`, else `%LOCALAPPDATA%\Programs\` on
Windows), and clones this tool into `<data home>/hermes-profiles-tool` so `update` can move it.

`--profiles a,b` imports only those; `--token-env NAME` / `--token VALUE` declare how the source
authenticates; `--no-tool` leaves the installed copy alone.

## Commands

```
hermes-profiles                      what the source holds, and what differs here
hermes-profiles doctor               per profile: in sync, differs, missing, memories
hermes-profiles source [<git-url> [--branch <name>] [--token-env <NAME> | --token <VAL>] | off]
hermes-profiles export <profile> [--group <g>] [--only a,b] [--without c] [--to <dir> | --push]
hermes-profiles import <dir> [--as <name>]
hermes-profiles import --pull [<profile>] [--as <name>]     no name: every profile in the source
hermes-profiles show <profile>
hermes-profiles check                is the clone behind the source?
hermes-profiles local                just this machine's profiles
hermes-profiles update               pull this tool and refresh the installed copy
hermes-profiles help
```

Bare `hermes-profiles` is the status view: what the source holds, what differs, what is missing.

## The token

The source holds a repository and a branch. The token is the caller's, looked for in this order:

1. `--token-env CREWS_TOKEN` — the name of an environment variable (keeps it out of files);
2. `--token <VALUE>` — stored in `<data home>/profiles-source.json`, mode 0600;
3. **`gh`** — if the GitHub CLI is signed in, its token is used;
4. otherwise git's own credential (helper, deploy key, agent).

The permission follows the action: `import --pull` needs read, `export --push` needs write. The
token rides only the git command that needs it — as credentials in an ephemeral URL — the clone is
put back to its clean URL right after, and no message prints it.

## What is never published

Sessions, checkpoints, caches, `.env`, credentials. An export refuses a memory file that carries a
token or a private key. `memories/` is carried but **not** declared in `distribution.yaml`: the
manifest lists what Hermes' installer owns, and declaring a path it refuses would be protection
that is not there.

## Why a CLI and not a plugin

Installing is an act from outside a profile: the command has to find Hermes, decide which profiles
exist, and write where the machine keeps its commands. A plugin runs inside one profile and cannot
do any of that. The tool still writes through the core — `hermes profile install|update` for the
profile itself, plain git for the source.

## Tests

```bash
python3 -m unittest discover -s tests
```

They run without Hermes: git repositories are made in a temporary directory, `hermes` is mocked at
the boundary where it is called.

