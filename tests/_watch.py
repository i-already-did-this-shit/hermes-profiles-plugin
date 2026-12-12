# ---------------------------------------------------------------- watching a profile


WATCH = "profiles-watch.json"


def watch_path() -> Path:
    """The watch list: `<data home>/profiles-watch.json`. Opt-in, and empty until someone turns it on."""
    return data_home() / WATCH


def load_watch() -> dict:
    try:
        data = json.loads(watch_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"enabled": False, "profiles": {}}
    if not isinstance(data, dict):
        return {"enabled": False, "profiles": {}}
    data.setdefault("enabled", False)
    if not isinstance(data.get("profiles"), dict):
        data["profiles"] = {}
    return data


def save_watch(data: dict) -> None:
    path = watch_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def local_fingerprint(name: str) -> dict[str, str]:
    """What this profile holds right now — the thing a baseline is compared against."""
    home = profiles_dir() / name
    return fingerprint(home, owned(home)) if home.is_dir() else {}


def source_fingerprint(name: str) -> tuple[dict[str, str], str]:
    """(what the source holds for it, problem). Empty when it is not in the source."""
    source = load_source()
    if not source.get("url"):
        return {}, "no source declared"
    root, error = ensure_clone(source)
    if error:
        return {}, "the source clone is not readable"
    group = group_of(root, name)
    if group is None:
        return {}, "not in the source"
    target = distribution_dir(root, group, name)
    return fingerprint(target, owned(target)), ""


def moved(before: dict[str, str], after: dict[str, str]) -> tuple[int, int, int]:
    added = len(set(after) - set(before))
    removed = len(set(before) - set(after))
    changed = len([path for path in set(before) & set(after) if before[path] != after[path]])
    return added, changed, removed


def set_baseline(data: dict, name: str) -> None:
    """Record the state export/import just reconciled — the line drift is measured from."""
    entry = data["profiles"].get(name) or {}
    entry["baseline"] = local_fingerprint(name)
    entry["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    data["profiles"][name] = entry


def watch_state(name: str, entry: dict) -> dict:
    """What changed since the baseline, and whether the source moved as well.

    Telling someone to export just because the local copy differs would have them overwrite the
    repository's newer content with an older profile. So the two movements are measured apart.
    """
    base = entry.get("baseline") or {}
    now = local_fingerprint(name)
    source_now, source_problem = source_fingerprint(name)
    local_added, local_changed, local_removed = moved(base, now)
    source_added, source_changed, source_removed = moved(base, source_now) if base else (0, 0, 0)
    local_moved = bool(local_added or local_changed or local_removed)
    source_moved = bool(source_added or source_changed or source_removed)
    return {"name": name, "local": (local_added, local_changed, local_removed),
            "source": (source_added, source_changed, source_removed),
            "local_moved": local_moved, "source_moved": source_moved,
            "source_problem": source_problem, "has_baseline": bool(base)}


def watch_line(state: dict) -> str:
    """One line per watched profile, with the move that makes sense — never a blind export."""
    added, changed, removed = state["local"]
    mine = (f"local changed ({added}+ {changed}~ {removed}-)" if state["local_moved"]
            else "local unchanged")
    if not state["has_baseline"]:
        return f"  {state['name']}: no baseline yet — htshare watch {state['name']} again"
    if state["local_moved"] and state["source_moved"]:
        return (f"  {state['name']}: {mine}, and the source moved too — "
                f"htshare diff {state['name']} before choosing")
    if state["local_moved"]:
        return (f"  {state['name']}: {mine} → publish it: "
                f"htshare export {state['name']} --push")
    if state["source_moved"]:
        return f"  {state['name']}: the source moved → htshare import --pull {state['name']}"
    return f"  {state['name']}: unchanged"


def cmd_watch(parts: list[str]) -> tuple[str, int]:
    """`htshare watch on|off|check|<profile>...` — the opt-in that makes drift visible."""
    data = load_watch()
    rest = [part for part in parts[1:] if not part.startswith("--")]
    if not rest:
        if not data["profiles"]:
            state = "off" if not data["enabled"] else "on, watching nothing"
            return (f"watch is {state}\n"
                    f"  turn it on: htshare watch on\n"
                    f"  then mark:  htshare watch <profile> [<profile>...]"), 0
        lines = [f"watch is {'on' if data['enabled'] else 'off'} · "
                 f"{len(data['profiles'])} profile(s) marked"]
        for name in sorted(data["profiles"]):
            lines.append(watch_line(watch_state(name, data["profiles"][name])))
        return "\n".join(lines), 0

    action = rest[0]
    if action in {"on", "off"}:
        data["enabled"] = action == "on"
        save_watch(data)
        return (f"watch is {action}" + ("" if action == "on" else " — the marks are kept")), 0
    if action == "check":
        if not data.get("enabled"):
            return ("watch is off — nothing is being measured\n"
                    "  turn it on: htshare watch on"), 0
        if not data["profiles"]:
            return "watch is on, watching nothing — htshare watch <profile>", 0
        lines = []
        drifted = 0
        for name in sorted(data["profiles"]):
            state = watch_state(name, data["profiles"][name])
            if state["local_moved"]:
                drifted += 1
            lines.append(watch_line(state))
        head = f"{len(data['profiles'])} watched · {drifted} with local changes"
        return "\n".join([head, *lines]), (0 if not drifted else 1)
    if "--none" in parts:
        removed = [name for name in rest if name in data["profiles"]]
        for name in removed:
            data["profiles"].pop(name, None)
        save_watch(data)
        return (f"unmarked: {', '.join(removed)}" if removed
                else "none of those were marked"), 0

    unknown = [name for name in rest if not (profiles_dir() / name).is_dir()]
    if unknown:
        near = difflib.get_close_matches(unknown[0], local_profiles(), n=1)
        hint = f" — did you mean '{near[0]}'?" if near else ""
        return f"no such profile here: {', '.join(unknown)}{hint}", 2
    if not data.get("enabled"):
        data["enabled"] = True
    for name in rest:
        data["profiles"].setdefault(name, {})
        if not data["profiles"][name].get("baseline"):
            set_baseline(data, name)          # the state as it is now: drift is measured from here
    save_watch(data)
    return ("watching: " + ", ".join(rest)
            + "\n  from now on: htshare watch check   ·   and bare `htshare` shows it when it drifts"), 0
