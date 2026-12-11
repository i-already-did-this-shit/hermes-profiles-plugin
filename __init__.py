"""hermes-profiles: move Hermes profiles between machines through a source you declare.

A profile is exported as a distribution — the shape Hermes' own installer reads: `distribution.yaml`
at the root, then `SOUL.md`, `config.yaml`, `skills/`, `cron/jobs.json`, `hooks/`, `agents/` — plus
`memories/`, which the installer refuses to touch and this plugin puts in place after it runs.

    /profiles                        what the source holds, and what differs here
    /profiles source <git-url>       where profiles come from and go to
    /profiles export <profile>       write it to a directory, or --push it to the source
    /profiles import <dir>           install it here, memories included
    /profiles import --pull <name>   pull the source, then install that profile

The token is the caller's: a named environment variable, a stored one, or a signed-in `gh`.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

DIST_NAME = "hermes-profiles"
SENTINEL = "distribution.yaml"

FILES = ("SOUL.md", "config.yaml", "mcp.json")
DIRS = ("skills", "hooks", "agents")
CRON = Path("cron/jobs.json")
MEMORIES = "memories"
SKIP = {".hub", ".locks"}
SKIP_PREFIX = (".usage", ".curator", ".bundled")
MEMORY_SKIP = (".lock", ".bak")            # locks and old versions: never published
DEFAULT_BRANCH = "main"
GIT_TIMEOUT = 120


def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip()


def data_home() -> Path:
    """The Hermes data home — the directory that holds ``profiles/``.

    ``$HERMES_HOME`` means different things depending on how Hermes was started: a data home in
    one layout, a profile inside it in another. Deciding by the parent alone put the answer at
    ``/opt`` in a container whose ``HERMES_HOME`` is ``/opt/data``. The directory that contains
    ``profiles/`` is the data home, whichever variable pointed at it.
    """
    explicit = _env("HERMES_REAL_HOME")
    if explicit:
        return Path(explicit).expanduser()
    starts = []
    if _env("HERMES_HOME"):
        starts.append(Path(_env("HERMES_HOME")).expanduser())
    starts.append(Path.home())
    for start in starts:
        for candidate in (start, *start.parents):
            if (candidate / "profiles").is_dir():
                return candidate
    for start in starts:
        if start.name == "profiles":
            return start.parent
        if (start.parent / "profiles").is_dir():
            return start.parent
    return Path.home() / ".hermes"


def profiles_dir() -> Path:
    """Where this machine keeps its profiles."""
    if _env("HERMES_PROFILES_DIR"):
        return Path(_env("HERMES_PROFILES_DIR")).expanduser()
    return data_home() / "profiles"


# ---------------------------------------------------------------- the source and its token


def source_path() -> Path:
    """Declared source and token: ``<data home>/profiles-source.json``, mode 0600."""
    return data_home() / "profiles-source.json"


def load_source() -> dict[str, str]:
    """The declared source, or ``{}``. A broken file means no source, never a crash."""
    try:
        data = json.loads(source_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_source(data: dict[str, str]) -> None:
    path = source_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def source_dir(source: dict[str, str]) -> Path:
    """The clone of the source. Derived, so it cannot point anywhere else."""
    declared = str(source.get("dir") or "").strip()
    return Path(declared).expanduser() if declared else data_home() / "profiles-repo"


def gh_token() -> str:
    """The token ``gh`` is signed in with, when the GitHub CLI is here and authenticated."""
    try:
        done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    if getattr(done, "returncode", 1) != 0:
        return ""
    return (getattr(done, "stdout", "") or "").strip()


def token_for(source: dict[str, str]) -> str:
    """The token this source runs with: named variable, then stored, then gh."""
    variable = str(source.get("token_env") or "").strip()
    if variable:
        value = _env(variable)
        if value:
            return value
    stored = str(source.get("token") or "").strip()
    if stored:
        return stored
    return gh_token()


def authenticated(url: str, token: str) -> str:
    """The same URL carrying credentials, for one command only. Nothing is written to disk."""
    if not token or not url.startswith(("http://", "https://")):
        return url
    scheme, _, rest = url.partition("://")
    if "@" in rest.split("/", 1)[0]:
        return url
    return f"{scheme}://x-access-token:{token}@{rest}"


def redact(text: str, token: str) -> str:
    """Nothing this plugin prints may carry the token back out."""
    return text.replace(token, "***") if token else text


def git_error(action: str, output: str, token: str) -> str:
    """What failed, which permission that action needs, and what git said."""
    needs = ("read access (Contents: read) to clone or pull profiles"
             if action in {"clone", "pull", "fetch"}
             else "write access (Contents: write) to push profiles")
    said = redact(output.strip(), token).splitlines()
    detail = f"\n  git said: {said[0]}" if said else ""
    hint = ("\n  what supplies the token: --token-env <NAME>, --token <VALUE>, a signed-in "
            "`gh auth login`, or this machine's git credential — an import needs read, "
            "an export needs write")
    return f"REFUSED — git {action} failed. It needs {needs}.{detail}{hint}"


def run_git(args: list[str], cwd: Path, timeout: int = GIT_TIMEOUT) -> tuple[int, str]:
    """Run git and hand back what it said. The plugin never keeps a credential itself."""
    try:
        done = subprocess.run(["git", "-c", "credential.helper=", *args], cwd=str(cwd),
                              capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    text = (getattr(done, "stdout", "") or getattr(done, "stderr", "") or "").strip()
    return getattr(done, "returncode", 1), str(text)


def ensure_identity(directory: Path) -> None:
    """Commits need an author. Keep the machine's, and fall back to a neutral one for the clone."""
    for key, value in (("user.name", "hermes-profiles"), ("user.email", "profiles@localhost")):
        code, out = run_git(["config", key], directory)
        if code != 0 or not out.strip():
            run_git(["config", key, value], directory)


def fetch_branch(directory: Path, url: str, branch: str, token: str) -> tuple[int, str]:
    """Fetch one branch with the credential this source uses, and move origin/<branch> with it.

    `git fetch origin` reads the remote's URL — the clean one — and this plugin disables the
    credential helper, so a fetch by remote name has no credential at all. The URL carries it,
    and the tracking ref is moved explicitly because fetching a URL does not.
    """
    code, out = run_git(["fetch", authenticated(url, token), branch], directory)
    if code == 0:
        run_git(["update-ref", f"refs/remotes/origin/{branch}", "FETCH_HEAD"], directory)
    return code, out


def ensure_clone(source: dict[str, str]) -> tuple[Path, str]:
    """The local clone of the source, cloning it once when needed. (path, error)."""
    url = str(source.get("url") or "").strip()
    if not url:
        return Path("."), ("no source declared\n"
                           "  declare one: /profiles source <git-url>\n"
                           "  or export to a directory: /profiles export <profile> --to <dir>")
    directory = source_dir(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
    if (directory / ".git").is_dir():
        return directory, ""
    directory.parent.mkdir(parents=True, exist_ok=True)
    token = token_for(source)
    code, out = run_git(["clone", "--branch", branch, authenticated(url, token), str(directory)],
                        directory.parent)
    if code != 0:
        return directory, git_error("clone", out, token)
    # git clone writes the URL it was given into .git/config, credentials and all.
    if token and authenticated(url, token) != url:
        run_git(["remote", "set-url", "origin", url], directory)
    return directory, ""


# ---------------------------------------------------------------- what a profile carries


def owned(home: Path) -> list[str]:
    """What this profile can hand to a distribution, in manifest order."""
    names = [name for name in FILES if (home / name).is_file()]
    if (home / MEMORIES).is_dir():
        names.append(MEMORIES)
    if (home / "skills").is_dir():
        names.append("skills")
    if (home / CRON).is_file():
        names.append(str(CRON))
    names += [name for name in DIRS
              if name != "skills" and (home / name).is_dir() and any((home / name).iterdir())]
    return names


def skip_memory(name: str) -> bool:
    return name.endswith(".lock") or ".bak" in name


def copy_tree(source: Path, target: Path, skip_file=None) -> None:
    """Copy a directory, turning every symlink into the real thing."""
    target.mkdir(parents=True, exist_ok=True)
    for entry in sorted(source.iterdir()):
        if entry.name in SKIP or entry.name.startswith(SKIP_PREFIX):
            continue
        if skip_file and skip_file(entry.name):
            continue
        destination = target / entry.name
        real = entry.resolve() if entry.is_symlink() else entry
        if not real.exists():
            print(f"  skipped {entry.name}: symlink points nowhere", file=sys.stderr)
            continue
        if real.is_dir():
            if destination.is_symlink() or destination.is_file():
                destination.unlink()
            copy_tree(real, destination, skip_file)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.is_symlink():
                destination.unlink()
            shutil.copy2(real, destination)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(root: Path, names: list[str]) -> dict[str, str]:
    """Every file a distribution owns, by relative path, with its content hash.

    Symlinks are followed: a profile often holds skill trees as links, while the repository
    holds the real thing — the same content, and the comparison has to see that.
    """
    seen: dict[str, str] = {}
    for name in names:
        path = root / name
        if path.is_file():
            seen[name] = digest(path)
        elif path.is_dir():
            for directory, subdirs, files in os.walk(path, followlinks=True):
                subdirs[:] = sorted(d for d in subdirs
                                    if d not in SKIP and not d.startswith(SKIP_PREFIX))
                for file in sorted(files):
                    if file in SKIP or file.startswith(SKIP_PREFIX):
                        continue
                    full = Path(directory) / file
                    relative = str(full.relative_to(root))
                    if relative.startswith(MEMORIES + "/") and skip_memory(file):
                        continue
                    if full.is_file():
                        seen[relative] = digest(full)
    return seen


def difference(source: Path, target: Path, names: list[str]) -> tuple[list[str], list[str], list[str]]:
    """(added, changed, removed): what exporting would do to the repository copy."""
    here, there = fingerprint(source, names), fingerprint(target, names)
    added = sorted(set(here) - set(there))
    removed = sorted(set(there) - set(here))
    changed = sorted(path for path in set(here) & set(there) if here[path] != there[path])
    return added, changed, removed


# Fine-grained tokens start with github_pat_, not ghp_ — that prefix is the one a user is most
# likely to be handed today, and leaving it out made the guard blind exactly where it mattered.
SECRET = re.compile(r"(github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{16,}"
                    r"|gh[pousr]_[A-Za-z0-9]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


def secrets_in(path: Path) -> list[str]:
    """Memory files that carry what must never be committed."""
    found = []
    if not path.is_dir():
        return found
    for file in sorted(path.rglob("*")):
        if file.is_file() and not file.is_symlink() and not skip_memory(file.name):
            try:
                if SECRET.search(file.read_text(errors="ignore")):
                    found.append(file.name)
            except OSError:
                continue
    return found


# ---------------------------------------------------------------- the manifest


def declared_entries(target: Path) -> Optional[list[str]]:
    """What the manifest says this distribution carries, or None when there is no manifest."""
    path = target / SENTINEL
    if not path.is_file():
        return None
    entries: list[str] = []
    inside = False
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("distribution_owned:"):
            inside = True
            continue
        if not inside:
            continue
        if stripped.startswith("- "):
            entries.append(stripped[2:].strip())
        elif stripped and not line.startswith((" ", "\t")):
            break
    return entries


def write_manifest(target: Path, name: str, names: list[str]) -> bool:
    """Rewrite distribution.yaml, keeping the fields a human curates."""
    path = target / SENTINEL
    version, description = "0.1.0", f"Hermes profile {name}"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(":")
            if key == "version" and value.strip():
                version = value.strip().strip('"')
            elif key == "description" and value.strip():
                description = value.strip()
    declared = [entry for entry in names if entry != MEMORIES]
    rendered = "\n".join([
        f"name: {name}",
        f"version: {version}",
        f"description: {description}",
        "author: local",
        'hermes_requires: ""',
        "distribution_owned:",
        *[f"  - {entry}" for entry in declared],
    ]) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == rendered:
        return False
    path.write_text(rendered, encoding="utf-8")
    return True


def base_entries(source: Path, target: Path) -> list[str]:
    """What this distribution carries: the manifest's word, with memories always on board."""
    owned_now = owned(source)
    declared = declared_entries(target)
    if declared is None:
        return owned_now
    return [entry for entry in owned_now if entry in declared or entry == MEMORIES]


def select(names: list[str], only: list[str], without: list[str]) -> list[str]:
    """Narrow what travels. ``cron`` matches ``cron/jobs.json``."""
    def hit(name: str, wanted: str) -> bool:
        return name == wanted or name.startswith(wanted.rstrip("/") + "/")

    chosen = names
    if only:
        chosen = [n for n in chosen if any(hit(n, w) for w in only)]
    if without:
        chosen = [n for n in chosen if not any(hit(n, w) for w in without)]
    return chosen


# ---------------------------------------------------------------- export


def published(root: Path) -> list[tuple[str, str]]:
    """(group, profile) for every distribution in the clone.

    Two shapes are read: a shelf (``<group>/<profile>/``) and a repository that is one profile,
    with the manifest at its root — a single-profile source should not need an invented group.
    """
    if not root.is_dir():
        return []
    found = {(manifest.parent.parent.name, manifest.parent.name)
             for manifest in root.glob(f"*/*/{SENTINEL}")}
    if (root / SENTINEL).is_file():
        found.add(("", declared_name(root) or root.name))
    return sorted(found)


def distribution_dir(root: Path, group: str, profile: str) -> Path:
    """Where that distribution lives inside the clone."""
    return (root / group / profile) if group else root


def group_of(root: Path, name: str) -> Optional[str]:
    for group, profile in published(root):
        if profile == name:
            return group
    return None


def local_profiles() -> list[str]:
    """Profiles this machine holds."""
    home = profiles_dir()
    if not home.is_dir():
        return []
    return sorted(path.name for path in home.iterdir()
                  if path.is_dir() and not path.name.startswith((".", "_"))
                  and ((path / "config.yaml").is_file() or (path / "SOUL.md").is_file()))


def export_profile(name: str, group: str, only: list[str], without: list[str],
                   to: str, push: bool, dry_run: bool) -> str:
    home = profiles_dir() / name
    if not home.is_dir():
        near = difflib.get_close_matches(name, local_profiles(), n=3)
        hints = [f"did you mean '{near[0]}'?"] if near else []
        hints.append("see what this machine has: /profiles --local")
        return say(f"no profile called '{name}' in {profiles_dir()}", *hints)

    if push:
        source = load_source()
        if not source.get("url"):
            return say("no source declared",
                       "declare one: /profiles source <git-url> [--branch main]",
                       f"or export to a directory: /profiles export {name} --to <dir>")
        root, error = ensure_clone(source)
        if error:
            return "REFUSED — " + error
    else:
        if not to:
            return wrong("export", "where? give --to <dir>, or declare a source with "
                                   "/profiles source <url> and use --push")
        root = Path(to).expanduser()

    if push:
        group = group or group_of(root, name) or ""
        if not group:
            known = sorted({g for g, _ in published(root)})
            return say(f"'{name}' is not in the source yet, so it needs a group",
                       f"groups there: {', '.join(known) if known else '(none yet)'}",
                       f"publish it: /profiles export {name} --group {known[0] if known else 'gsd'}")
        target = root / group / name
    else:
        # a directory export is just this profile, unless the caller asked for a group
        group = group or group_of(root, name) or ""
        target = root / group / name if group else root / name

    owned_now = owned(home)
    if not owned_now:
        return say(f"'{name}' holds nothing to export",
                   f"an export carries at least one of: {', '.join(FILES)}, skills, cron/jobs.json")
    declared = declared_entries(target)
    base = base_entries(home, target)
    if only:
        floor = set(base) if declared is not None else set()
        wanted = floor | set(select(owned_now, only, []))
        names = [entry for entry in owned_now if entry in wanted]
    elif without:
        names = select(base, [], without)
    else:
        names = list(base)
    if not names:
        return say(f"nothing of '{name}' matches what you asked to export",
                   f"it holds: {', '.join(owned_now)}",
                   f"try: /profiles export {name} --only {owned_now[0]}")

    leaked = secrets_in(home / MEMORIES) if MEMORIES in names else []
    if leaked:
        return say(f"REFUSED — '{name}' would publish credentials from memories: {', '.join(leaked)}",
                   "remove the secret from the memory file first — a private repository is "
                   "still a repository",
                   f"look: {home / MEMORIES}")

    added, changed, removed = difference(home, target, names)
    label = f"{group}/{name}" if group else name
    if dry_run:
        lines = [f"{label}: {len(names)} of {len(owned_now)} "
                 f"({', '.join(names)}) · would add {len(added)}, change {len(changed)}, "
                 f"remove {len(removed)}"]
        for kind, paths in (("add", added), ("change", changed), ("remove", removed)):
            lines += [f"  {kind:6s} {path}" for path in paths]
        if not (added or changed or removed):
            lines.append("  nothing would change")
        return "\n".join(lines)

    for entry in names:
        if entry == MEMORIES:
            copy_tree(home / entry, target / entry, skip_memory)
        elif entry == "skills" or entry in DIRS:
            copy_tree(home / entry, target / entry)
        else:
            destination = target / entry
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(home / entry, destination)

    keep = fingerprint(home, names)
    roots = {entry.split("/")[0] for entry in names}
    for path in sorted(target.rglob("*")):
        if not path.is_file() or path.name == SENTINEL:
            continue
        relative = str(path.relative_to(target))
        if relative.split("/")[0] in roots and relative not in keep:
            path.unlink()
    for entry in owned_now:
        if entry in names:
            continue
        path = target / entry
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    for path in sorted(target.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()

    rewritten = write_manifest(target, name, [entry for entry in owned_now if entry in names])
    label = f"{group}/{name}" if group else name
    lines = [f"{label}: {len(names)} of {len(owned_now)} "
             f"({', '.join(names)}) · {len(added)} added, {len(changed)} changed, "
             f"{len(removed)} removed" + (", manifest rewritten" if rewritten else "")]
    if without:
        excluded = ", ".join(entry for entry in owned_now if entry not in names)
        if excluded:
            lines.append(f"  no longer part of this distribution: {excluded} — out of the "
                         f"manifest too, so an update will not bring it back")
    if not push:
        lines.append(f"  exported to {target}")
        lines.append(f"  import it anywhere with: /profiles import {target}")
        return "\n".join(lines)

    source = load_source()
    token = token_for(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    ensure_identity(root)
    code, out = run_git(["add", "-A"], root)
    if code != 0:
        return f"REFUSED — git add failed: {redact(out, token)}"
    code, out = run_git(["commit", "-m", f"profile bundle: {group}/{name}"], root)
    if code != 0 and "nothing to commit" not in out.lower():
        return (f"REFUSED — git commit failed: {redact(out, token)}\n"
                f"  git needs an identity in the clone:\n"
                f"  git -C {root} config user.name \"...\" && "
                f"git -C {root} config user.email \"...\"")
    code, out = run_git(["push", authenticated(str(source.get("url")), token), f"HEAD:{branch}"], root)
    if code != 0:
        return git_error("push", out, token)
    fetch_branch(root, str(source.get("url")), branch, token)   # the push went by URL
    lines.append(f"  pushed to {source.get('url')} · branch {branch}")
    return "\n".join(lines)


# ---------------------------------------------------------------- import


def hermes_binary() -> str:
    """The Hermes CLI on this machine, wherever it lives."""
    for candidate in (_env("HERMES_BIN"), shutil.which("hermes") or "", "/opt/hermes/bin/hermes"):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return ""


def run_hermes(args: list[str]) -> tuple[int, str]:
    binary = hermes_binary()
    if not binary:
        return 1, ("no `hermes` on this machine\n"
                   "  set HERMES_BIN to the CLI, or run this from a shell where it resolves")
    try:
        done = subprocess.run([binary, *args], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    text = (getattr(done, "stdout", "") or getattr(done, "stderr", "") or "").strip()
    return getattr(done, "returncode", 1), str(text)


def copy_memories(source: Path, target: Path) -> tuple[int, Optional[Path]]:
    """Replace the profile's memories with the source's, backing up what was there."""
    if not source.is_dir():
        return 0, None
    backup: Optional[Path] = None
    if target.is_dir() and any(p for p in target.iterdir() if not p.name.endswith(".lock")):
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup = target.parent / "backups" / f"memories-{stamp}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(target, backup)
    target.mkdir(parents=True, exist_ok=True)
    written = 0
    for entry in sorted(source.iterdir()):
        if skip_memory(entry.name):
            continue
        destination = target / entry.name
        if entry.is_dir():
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(entry, destination)
        else:
            shutil.copy2(entry, destination)
        written += 1
    return written, backup


def import_distribution(directory: Path, as_name: str) -> str:
    """Install a distribution and place its memories, which Hermes' installer refuses to touch."""
    if not (directory / SENTINEL).is_file():
        near = ""
        parent = directory.parent
        if parent.is_dir():
            names = sorted(p.name for p in parent.iterdir() if (p / SENTINEL).is_file())
            near = f"\n  distributions in {parent}: {', '.join(names) or '(none)'}"
        return (f"REFUSED — {directory} is not a distribution: no {SENTINEL} inside{near}\n"
                f"  make one with: /profiles export <profile> --to <dir>")

    name = as_name or declared_name(directory) or directory.name
    local = profiles_dir() / name
    # Hermes has three states, not two: a profile installed from a distribution (update works),
    # a profile that exists but was never one (only install --force can replace it), and nothing.
    has_manifest = (local / SENTINEL).is_file()
    exists = local.is_dir() and any(local.iterdir())
    forced = exists and not has_manifest
    if has_manifest:
        command, verb, past = ["profile", "update", name, "-y"], "update", "updated"
    elif forced:
        command = ["profile", "install", str(directory), "--name", name, "--force", "-y"]
        verb, past = "install", "installed"
    else:
        command = ["profile", "install", str(directory), "--name", name, "-y"]
        verb, past = "install", "installed"
    code, out = run_hermes(command)
    if code != 0:
        first = out.splitlines()[-1] if out else "no output"
        return (f"REFUSED — `hermes profile {verb}` failed: {first}\n"
                f"  run it by hand: hermes {' '.join(command[:3])}")

    written, backup = copy_memories(directory / MEMORIES, local / MEMORIES)
    lines = [f"'{name}' {past} · {written} memor(y)/ies in place"]
    if forced:
        lines.append("  replaced a profile that was not installed from a distribution "
                     "(it had no distribution.yaml)")
    # update re-reads the source recorded inside the profile; when that is another checkout, what
    # landed is not what this directory holds — say so instead of claiming sync.
    if has_manifest:
        names = base_entries(directory, directory)
        added, changed, removed = difference(directory, local, names)
        if added or changed or removed:
            lines.append(f"WARNING: the profile follows another source — {len(added)} added, "
                         f"{len(changed)} changed, {len(removed)} removed versus {directory}")
            lines.append(f"  make this source the one: hermes profile install {directory} "
                         f"--name {name} --force")
    if backup:
        lines.append(f"  previous memories kept at {backup.relative_to(local.parent)}")
    missing = [p for p in ("SOUL.md", "config.yaml") if not (local / p).is_file()]
    if missing:
        lines.append(f"WARNING: the distribution carried no {', '.join(missing)}")
    lines.append(f"  use it: hermes -p {name} chat")
    return "\n".join(lines)


def declared_name(directory: Path) -> str:
    """The name inside distribution.yaml, when it is there."""
    try:
        for line in (directory / SENTINEL).read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "name":
                return value.strip().strip('"')
    except OSError:
        pass
    return ""


def import_all_from_source() -> str:
    """Pull the source once, then install or update every distribution it holds."""
    source = load_source()
    root, error = ensure_clone(source)
    if error:
        return "REFUSED — " + error
    token = token_for(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    code, out = run_git(["pull", "--ff-only", authenticated(str(source.get("url")), token), branch], root)
    if code != 0 and "up to date" not in out.lower():
        return git_error("pull", out, token)
    targets = published(root)
    if not targets:
        return f"the source holds no distribution: {root}"
    lines = []
    failed = 0
    for group, profile in targets:
        out = import_distribution(distribution_dir(root, group, profile), "")
        lines.append(out.splitlines()[0])
        if out.startswith("REFUSED"):
            failed += 1
    head = f"{len(targets)} distribution(s) from the source"
    if failed:
        head += f" · {failed} refused"
    return "\n".join([head, *[f"  {line}" for line in lines]])


def import_from_source(wanted: str, as_name: str) -> str:
    source = load_source()
    root, error = ensure_clone(source)
    if error:
        return "REFUSED — " + error
    token = token_for(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    code, out = run_git(["pull", "--ff-only", authenticated(str(source.get("url")), token), branch], root)
    if code != 0 and "up to date" not in out.lower():
        return git_error("pull", out, token)
    group = group_of(root, wanted)
    if group is None:
        here = sorted(profile for _, profile in published(root)) or ["(none)"]
        near = difflib.get_close_matches(wanted, [p for _, p in published(root)], n=1)
        hint = f"\n  did you mean '{near[0]}'?" if near else ""
        return f"'{wanted}' is not in the source{hint}\n  profiles there: {', '.join(here)}"
    return import_distribution(distribution_dir(root, group, wanted), as_name)


# ---------------------------------------------------------------- the command surface


USAGE = (
    "profiles — move Hermes profiles between machines\n"
    "  /profiles                            what the source holds, and what differs here\n"
    "  /profiles --local                    just this machine's profiles\n"
    "  /profiles show <profile>             what it carries, part by part\n"
    "  /profiles check                      is the clone behind the source?\n"
    "  /profiles source [<git-url> [--branch <name>] [--token-env <NAME> | --token <VALUE>] | off]\n"
    "  /profiles export <profile> [--group <g>] [--only a,b] [--without c] [--to <dir> | --push]\n"
    "  /profiles import <dir> [--as <name>]\n"
    "  /profiles import --pull [<profile>]  [--as <name>]   no name: every profile in the source\n"
    "  /profiles help"
)

VERB_USAGE = {
    "show": "/profiles show <profile>",
    "check": "/profiles check          ·  is the clone behind the source?",
    "source": "/profiles source [<git-url> [--branch <name>] [--token-env <NAME> | --token <VAL>] | off]",
    "export": "/profiles export <profile> [--group <g>] [--only a,b] [--without c] "
              "[--to <dir> | --push]",
    "import": "/profiles import <dir> [--as <name>]  ·  /profiles import --pull [<profile>] "
              "(no name: all)",
}

HELP = (
    "A profile travels as a distribution: what Hermes' own installer reads (distribution.yaml,\n"
    "SOUL.md, config.yaml, skills/, cron/jobs.json, hooks/, agents/) plus memories/ — which the\n"
    "installer refuses to touch and this plugin places after it runs.\n"
    "\n"
    "USING IT\n"
    "  /profiles export gsd-phase-executor --to ~/bundles   one profile, a directory\n"
    "  /profiles export gsd-phase-executor --push           into the declared source\n"
    "  /profiles import ~/bundles/gsd-phase-executor        install it here\n"
    "  /profiles import --pull gsd-phase-executor           clone/pull, then install\n"
    "\n"
    "WHERE IT GOES\n"
    "  /profiles source <git-url> [--branch main]     where exports go and imports come from\n"
    "  --token-env <NAME>   the name of an environment variable holding the token\n"
    "  --token <VALUE>      the token itself, stored in profiles-source.json (0600)\n"
    "  with neither, a signed-in `gh` is used; with no gh, git's own credential.\n"
    "  an import (clone/pull) needs read; an export (push) needs the same token to have write.\n"
    "\n"
    "WHAT TRAVELS\n"
    "  everything the profile holds that is configuration: SOUL.md, config.yaml, mcp.json,\n"
    "  skills/, cron/jobs.json, hooks/, agents/, and memories/. Never sessions, caches, .env,\n"
    "  credentials — and an export refuses a memory file that carries one.\n"
    "\n"
    "WHAT DOES NOT COME BACK ON ITS OWN\n"
    "  memories: /profiles import copies them, keeping what was there under\n"
    "  <profile>/backups/memories-<stamp>/. The rest is Hermes' own install/update.\n"
    "\n"
    "READING A REFUSAL\n"
    "  The first line says what is wrong and, when it can, the closest name. Then the exact form\n"
    "  of the command. `git said:` quotes the remote — a permission, an expired token, a closed\n"
    "  repository. The token is never printed."
)


def wrong(verb: str, problem: str) -> str:
    """A command called wrong: what is wrong, the exact form, and where to read more."""
    usage = VERB_USAGE.get(verb) or "/profiles help"
    return f"{problem}\n  usage: {usage}\n  → /profiles help"


def say(problem: str, *hints: str) -> str:
    """A refusal that names the way out."""
    return "\n".join([problem, *(f"  {hint}" for hint in hints)])


def flag_value(parts: list[str], flag: str) -> tuple[str, str]:
    """(value, problem). A flag with nothing after it is said out loud, never guessed."""
    if flag not in parts:
        return "", ""
    index = parts.index(flag)
    if index + 1 >= len(parts) or parts[index + 1].startswith("--"):
        return "", f"{flag} needs a value right after it"
    return parts[index + 1], ""


def check_source() -> str:
    """Is the clone behind the source? Reads only: it never installs anything."""
    source = load_source()
    if not source.get("url"):
        return say("no source declared",
                   "set it: /profiles source https://github.com/<owner>/<repo> [--branch main]")
    root, error = ensure_clone(source)
    if error:
        return "REFUSED — " + error
    token = token_for(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    code, out = fetch_branch(root, str(source.get("url")), branch, token)
    if code != 0:
        return git_error("fetch", out, token)
    code, behind = run_git(["rev-list", "--count", f"HEAD..origin/{branch}"], root)
    if code != 0:
        return f"REFUSED — could not read the distance from origin/{branch}: {redact(behind, token)}"
    try:
        distance = int(behind.strip() or "0")
    except ValueError:
        distance = 0
    if distance == 0:
        return f"up to date — the clone matches origin/{branch}"

    code, changed = run_git(["diff", "--name-only", f"HEAD..origin/{branch}"], root)
    # Only a path that sits in a directory holding a distribution is a profile; `tools/x.py` is
    # not. The check is made against the source's tree, because a just-added profile is not in the
    # clone's working tree yet — fetch does not touch it.
    candidates = {(parts[0], parts[1]) for line in changed.splitlines()
                  for parts in [line.split("/")] if len(parts) >= 3}
    profiles = sorted({profile for group, profile in candidates
                       if run_git(["cat-file", "-e", f"origin/{branch}:{group}/{profile}/{SENTINEL}"],
                                  root)[0] == 0})
    lines = [f"behind origin/{branch} by {distance} commit(s)"]
    if profiles:
        lines.append(f"  profiles touched: {', '.join(profiles)}")
    lines.append("  read it: /profiles show <profile>   ·   apply it: /profiles import --pull <profile>")
    return "\n".join(lines)


def listing(local_only: bool = False) -> str:
    mine = local_profiles()
    if local_only:
        if not mine:
            return f"no profiles in {profiles_dir()}"
        return "\n".join(mine)

    source = load_source()
    if not source.get("url"):
        lines = ["no source declared — export works with directories until you set one",
                 "  set it: /profiles source <git-url> [--branch main]",
                 f"this machine: {', '.join(mine) or '(no profiles)'}"]
        return "\n".join(lines)
    root, error = ensure_clone(source)
    if error:
        return "REFUSED — " + error

    rows: list[tuple[str, str, str]] = []
    for group, profile in published(root):
        home = profiles_dir() / profile
        if not home.is_dir():
            rows.append((group or "-", profile, "not on this machine"))
            continue
        target = distribution_dir(root, group, profile)
        names = base_entries(home, target)
        added, changed, removed = difference(home, target, names)
        state = ("in sync" if not (added or changed or removed)
                 else f"differs ({len(added)}+ {len(changed)}~ {len(removed)}-)")
        rows.append((group, profile, state))
    for profile in sorted(set(mine) - {p for _, p in published(root)}):
        rows.append(("-", profile, "not in the source"))
    if not rows:
        return f"nothing here yet: {root} holds no distribution"
    width = max(len(profile) for _, profile, _ in rows)
    body = [f"{group:10s} {profile:{width}s}  {state}" for group, profile, state in rows]
    body.append(f"\n{len(rows)} profile(s) · source {source['url']} · clone {root}")
    body.append("  is the clone behind? /profiles check")
    return "\n".join(body)


def show_profile(name: str) -> str:
    home = profiles_dir() / name
    if not home.is_dir():
        near = difflib.get_close_matches(name, local_profiles(), n=1)
        hint = f" — did you mean '{near[0]}'?" if near else ""
        return say(f"no profile called '{name}' in {profiles_dir()}{hint}",
                   "see what this machine has: /profiles --local")

    source = load_source()
    group, target, state = "", home, ""
    if source.get("url"):
        root, error = ensure_clone(source)
        if not error:
            found = group_of(root, name)
            if found is not None:
                group = found
                target = distribution_dir(root, group, name)
                added, changed, removed = difference(home, target, base_entries(home, target))
                state = ("in sync" if not (added or changed or removed)
                         else f"differs ({len(added)}+ {len(changed)}~ {len(removed)}-)")
    header = f"{group}/{name}" if group else f"{name} (not in the source)"
    if state:
        header += f"  —  {state}"
    lines = [header]
    for entry in base_entries(home, target):
        path = home / entry
        if path.is_file():
            size = path.stat().st_size
            detail = f"{size} B" if size < 1024 else f"{size / 1024:.1f} KB"
        elif entry == MEMORIES:
            detail = ", ".join(sorted(p.name for p in path.iterdir() if not skip_memory(p.name)))
        else:
            detail = f"{len(fingerprint(home, [entry]))} file(s)"
        carrier = "tools: /profiles import" if entry == MEMORIES else "hermes profile install/update"
        lines.append(f"  {entry:16s} {detail:34s} {carrier}")
    lines.append(f"\n  export some of it: /profiles export {name} --only memories")
    lines.append(f"  export all but one: /profiles export {name} --without skills")
    return "\n".join(lines)


def cmd_source(parts: list[str]) -> str:
    if len(parts) == 1:
        source = load_source()
        if not source.get("url"):
            return say("no source declared",
                       "set it: /profiles source https://github.com/<owner>/<repo> [--branch main]",
                       "<owner> is your user or an organization — https, ssh://, git@ and file:// work",
                       f"file: {source_path()}")
        variable = str(source.get("token_env") or "")
        if variable:
            auth = f"token from ${variable} " + ("(set)" if _env(variable) else "(NOT set here)")
        elif source.get("token"):
            auth = f"token stored in {source_path()} (0600)"
        elif gh_token():
            auth = "gh — the token `gh auth` is signed in with"
        else:
            auth = "nothing declared and gh is not signed in — git uses this machine's credential"
        directory = source_dir(source)
        cloned = (directory / ".git").is_dir()
        return "\n".join([
            f"source: {source['url']} · branch {source.get('branch') or DEFAULT_BRANCH}",
            f"  auth:  {auth}",
            f"  clone: {directory} ({'cloned' if cloned else 'cloned on first use'})",
            f"  export: /profiles export <profile> --push  (needs write)",
            f"  import: /profiles import --pull <profile>  (needs read)",
        ])
    value = parts[1]
    if value in {"off", "none", "-"}:
        save_source({})
        return "source cleared. Export and import work with directories only."
    if not (value.startswith(("http://", "https://", "ssh://", "git@", "file://"))
            or value.endswith(".git")):
        return wrong("source", f"'{value}' does not look like a git URL (https://…, ssh://…, git@…)")
    branch, problem = flag_value(parts, "--branch")
    if problem:
        return wrong("source", problem + " — e.g. --branch main")
    data: dict[str, str] = {"url": value, "branch": branch or DEFAULT_BRANCH}
    for flag, field in (("--token-env", "token_env"), ("--token", "token")):
        given, problem = flag_value(parts, flag)
        if problem:
            return wrong("source", problem + f" — e.g. {flag} "
                                              f"<{'NAME' if field == 'token_env' else 'TOKEN'}>")
        if given:
            data[field] = given
    save_source(data)
    lines = [f"source: {value} · branch {data['branch']}",
             f"  it is cloned on first use into {source_dir(data)}"]
    if data.get("token_env"):
        set_now = "set" if _env(data["token_env"]) else "NOT set on this machine"
        lines.append(f"  auth: token from ${data['token_env']} ({set_now})")
    elif data.get("token"):
        lines.append(f"  auth: token stored in {source_path()} (0600) — prefer --token-env, "
                     f"which keeps it out of files")
    else:
        lines.append("  auth: none declared — gh if signed in, else this machine's credential")
    lines.append("  export needs write · import needs read")
    return "\n".join(lines)


def cmd_export(parts: list[str]) -> str:
    if len(parts) < 2:
        return wrong("export", "which profile? /profiles export <profile> [--to <dir> | --push]")
    name = parts[1]
    group, problem = flag_value(parts, "--group")
    if problem:
        return wrong("export", problem + " — e.g. --group gsd")
    to, problem = flag_value(parts, "--to")
    if problem:
        return wrong("export", problem + " — e.g. --to ~/bundles")
    only, problem = flag_value(parts, "--only")
    if problem:
        return wrong("export", problem + " — e.g. --only memories")
    without, problem = flag_value(parts, "--without")
    if problem:
        return wrong("export", problem + " — e.g. --without skills")
    push = "--push" in parts
    dry = "--dry-run" in parts
    if not push and not to and not dry:
        return wrong("export", "where? give --to <dir>, or declare a source with "
                               "/profiles source <url> and use --push")
    return export_profile(name, group, [p.strip() for p in only.split(",") if p.strip()],
                          [p.strip() for p in without.split(",") if p.strip()],
                          to, push, dry)


def cmd_import(parts: list[str]) -> str:
    if len(parts) < 2:
        return wrong("import", "from where? /profiles import <dir> [--as <name>]  ·  "
                               "/profiles import --pull <profile>")
    as_name, problem = flag_value(parts, "--as")
    if problem:
        return wrong("import", problem + " — e.g. --as gsd-phase-executor")
    if parts[1] in {"--pull", "pull"}:
        if len(parts) > 2 and not parts[2].startswith("--"):
            return import_from_source(parts[2], as_name)
        # no name means all of them: pull once, then install or update what the source holds
        return import_all_from_source()
    return import_distribution(Path(parts[1]).expanduser(), as_name)


def handle_command(command: str = "", args: Optional[dict] = None, **_: Any) -> str:
    """The `/profiles` command."""
    parts = (command or "").split()
    if not parts:
        return listing()
    verb, rest = parts[0], parts[1:]
    if verb in {"help", "?"}:
        return HELP
    if verb in {"--local", "local"}:
        return listing(local_only=True)
    if verb in {"check", "status"}:
        return check_source()
    if verb == "show":
        if not rest:
            return wrong("show", "which profile? /profiles show <profile>")
        return show_profile(rest[0])
    if verb == "source":
        return cmd_source(parts)
    if verb == "export":
        return cmd_export(parts)
    if verb == "import":
        return cmd_import(parts)
    close = difflib.get_close_matches(verb, list(VERB_USAGE) + ["help"], n=1)
    hint = f" — did you mean '{close[0]}'?" if close else ""
    return f"unknown command '{verb}'{hint}\n\n" + USAGE


def register(ctx) -> None:
    ctx.register_command("profiles", handler=handle_command,
                         description="Move Hermes profiles between machines: source, export, import.")
