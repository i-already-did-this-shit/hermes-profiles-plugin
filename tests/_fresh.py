# ---------------------------------------------------------------- how fresh is this binary


def update_cache_path() -> Path:
    """`<data home>/hermes-teamshare/update.json` — this tool's own directory, its own file."""
    return data_home() / PRODUCT / "update.json"


def read_update_cache() -> dict:
    try:
        data = json.loads(update_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_update_cache(entry: dict) -> None:
    path = update_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def measure_behind() -> dict | None:
    """Ask the tool's own origin where it stands. Network happens here — never on a read path."""
    checkout = tool_checkout()
    if not (checkout / ".git").is_dir():
        return None
    code, branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], checkout)
    name = (branch.strip() or DEFAULT_BRANCH) if code == 0 else DEFAULT_BRANCH
    code, _ = run_git(["fetch", "--quiet", "origin", name], checkout)
    if code != 0:
        return None
    code, out = run_git(["rev-list", "--count", f"HEAD..origin/{name}"], checkout)
    if code != 0:
        return None
    try:
        behind = int(out.strip() or "0")
    except ValueError:
        return None
    remote = run_git(["rev-parse", "--short", f"origin/{name}"], checkout)[1].strip()
    running = run_git(["rev-parse", "--short", "HEAD"], checkout)[1].strip()
    entry = {"checked_at": time.time(), "branch": name, "running": running,
             "remote": remote, "behind": behind}
    write_update_cache(entry)
    return entry


def update_notice() -> str:
    """One line when the last measurement found this binary behind. Reads the cache, never the net."""
    data = read_update_cache()
    if not data:
        return ""
    try:
        behind = int(data.get("behind") or 0)
        checked = float(data.get("checked_at") or 0)
    except (TypeError, ValueError):
        return ""
    running = str(data.get("running") or "")
    branch = str(data.get("branch") or DEFAULT_BRANCH)
    if behind > 0:
        return (f"note: htshare {running} is {behind} commit(s) behind origin/{branch} — "
                f"htshare update")
    if checked and (time.time() - checked) > 7 * 86400:
        days = int((time.time() - checked) // 86400)
        return f"note: last update check {days} day(s) ago — htshare update"
    return ""


# ---------------------------------------------------------------- fields, not prose


def token_kind(source: dict) -> str:
    """Which credential this source would use — named, never printed."""
    if str(source.get("token_env") or "").strip():
        return f"env:{source['token_env']}"
    if str(source.get("token") or "").strip():
        return "stored"
    return "gh" if gh_token() else "none"


def state_json() -> dict:
    """The same facts the status prints, as fields an agent can read."""
    source = load_source()
    checkout = tool_checkout()
    rev = (run_git(["rev-parse", "--short", "HEAD"], checkout)[1].strip()
           if (checkout / ".git").is_dir() else "")
    cache = read_update_cache()
    behind = cache.get("behind") if cache else None
    payload: dict = {
        "tool": {"path": str(bin_dir() / TOOL), "rev": rev, "behind": behind,
                 "on_path": on_path(bin_dir())},
        "home_mismatch": bool(home_note()),
        "bin_dir": str(bin_dir()),
        "profiles": [],
        "source": {"url": source.get("url") or None,
                   "branch": str(source.get("branch") or DEFAULT_BRANCH),
                   "clone": str(source_dir(source)) if source.get("url") else None,
                   "token": token_kind(source)},
        "next": "",
    }
    mine = local_profiles()
    if not source.get("url"):
        payload["profiles"] = [{"name": name, "group": None, "state": "not in source"}
                               for name in mine]
        payload["next"] = "htshare source <git-url>"
        return payload
    root, error = ensure_clone(source)
    if error:
        payload["source"]["error"] = error.splitlines()[0]
        payload["next"] = "htshare source <git-url>"
        return payload
    seen = set()
    for group, name in published(root):
        row = plan_for(root, group, name)
        state = {"skip": "in sync", "update": "differs", "install": "not here"}[row["action"]]
        memories = profiles_dir() / name / MEMORIES
        payload["profiles"].append({
            "name": name, "group": group, "state": state,
            "memories": sorted(item.name for item in memories.glob("*")
                               if item.is_file() and not skip_memory(item.name))
            if memories.is_dir() else [],
        })
        seen.add(name)
    for name in sorted(set(mine) - seen):
        payload["profiles"].append({"name": name, "group": None, "state": "not in source"})
    differ = [row for row in payload["profiles"] if row["state"] == "differs"]
    missing = [row for row in payload["profiles"] if row["state"] == "not here"]
    payload["next"] = ("htshare import --pull --dry-run" if (differ or missing)
                       else "htshare doctor")
    return payload


def brief(strict: bool = False, as_json: bool = False) -> tuple[str, int]:
    """A short, fixed, deterministic answer for a program that runs this first."""
    data = state_json()
    if as_json:
        return json.dumps(data, indent=2, sort_keys=True), 0
    tool = data["tool"]
    profiles = data["profiles"]
    in_source = [row for row in profiles if row["group"]]
    counts = {state: sum(1 for row in in_source if row["state"] == state)
              for state in ("in sync", "differs", "not here")}
    local_only = [row["name"] for row in profiles if not row["group"]]
    watch = load_watch()
    watched = len(watch.get("profiles") or {})
    drifted = watch_summary()[0] if watch.get("enabled") else 0
    behind = tool["behind"]
    lines = [
        f"htshare {tool['rev'] or '—'} · behind {behind if behind is not None else 'unknown'}"
        f" · {tool['path']}" + ("" if tool["on_path"] else " (NOT on PATH)"),
        ("home data" if not data["home_mismatch"]
         else f"home MISMATCH · bin dir {data['bin_dir']}"),
        f"profiles {len(profiles)} · in source {len(in_source)}: "
        f"{counts['in sync']} sync, {counts['differs']} differ, {counts['not here']} missing"
        + (f" · local-only {len(local_only)}" if local_only else ""),
        f"source {data['source']['url'] or 'none'} · {data['source']['branch']} · "
        f"token {data['source']['token']}",
        f"watch {'off' if not watch.get('enabled') else f'on · {watched} marked · {drifted} differ'}",
        f"next {data['next']}",
    ]
    code = 1 if (strict and (behind or 0) > 0) else 0
    return "\n".join(lines), code
