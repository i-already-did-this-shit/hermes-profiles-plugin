# hermes-profiles

A Hermes plugin that moves profiles between machines through a source you declare.

A profile travels as a **distribution** — the shape Hermes' own installer reads (`distribution.yaml`,
`SOUL.md`, `config.yaml`, `skills/`, `cron/jobs.json`, `hooks/`, `agents/`) **plus `memories/`**,
which that installer refuses to touch and this plugin places after it runs, keeping a backup of
whatever was there.

## Install

```bash
hermes plugins install https://github.com/<owner>/hermes-profiles-plugin --enable
```

Or, working on the code:

```bash
ln -s <checkout> ~/.hermes/profiles/<profile>/plugins/hermes-profiles
hermes -p <profile> plugins enable hermes-profiles
```

## Use

```
/profiles                              what the source holds, and what differs here
/profiles --local                      just this machine's profiles
/profiles show gsd-phase-executor      what it carries, part by part

/profiles source https://github.com/<owner>/hermes-profiles --branch main
/profiles source off

/profiles export gsd-phase-executor --to ~/bundles      one profile, a directory
/profiles export gsd-phase-executor --push              into the declared source
/profiles export gsd-orchestrator --without cron        leave a part out for good
/profiles export gsd-orchestrator --only memories       just that part

/profiles import ~/bundles/gsd-phase-executor           install it here
/profiles import --pull gsd-phase-executor              clone/pull, then install
/profiles import x --as gsd-phase-executor              under another name
```

## The token

The source holds a repository and a branch. The token is the caller's, looked for in this order:

1. `--token-env CREWS_TOKEN` — the name of an environment variable (keeps it out of files);
2. `--token …` — stored in `<data home>/profiles-source.json`, mode 0600;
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

## Tests

```bash
python3 -m unittest discover -s tests
```
