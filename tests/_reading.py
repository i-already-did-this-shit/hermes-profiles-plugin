# ---------------------------------------------------------------- reading the machine


def behind(root: Path, source: dict[str, str], token: str) -> int | None:
    """How many commits the clone is behind its own branch. None when it cannot be measured."""
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    code, out = run_git(["rev-list", "--count", f"HEAD..origin/{branch}"], root)
    if code != 0:
        return None
    try:
        return int(out.strip() or "0")
    except ValueError:
        return None


def plan_for(root: Path, group: str, name: str) -> dict:
    """What an import would do with this profile, measured — not guessed from a timestamp."""
    local = profiles_dir() / name
    target = distribution_dir(root, group, name)
    if not local.is_dir():
        return {"name": name, "group": group, "where": "not here", "action": "install",
                "added": [], "changed": [], "removed": []}
    names = base_entries(local, target)
    added, changed, removed = difference(local, target, names)
    action = "skip" if not (added or changed or removed) else "update"
    return {"name": name, "group": group, "where": "in sync" if action == "skip"
            else f"differs ({len(added)}+ {len(changed)}~ {len(removed)}-)",
            "action": action, "added": added, "changed": changed, "removed": removed}


def status() -> tuple[str, int]:
    """The view with no argument: what this machine has, and the one command to run next."""
    source = load_source()
    mine = local_profiles()
    print(f"{PRODUCT} — this machine")
    print()
    print(f"  profiles   {len(mine)} here · {profiles_dir()}")
    if not source.get("url"):
        print("  source     none declared")
        print()
        print("  next       htshare source <git-url> [--branch main]")
        print("             htshare install --source <git-url>     (declares it and imports)")
        return "", 0

    root, error = ensure_clone(source)
    if error:
        print()
        print("  " + error.replace("\n", "\n  "))
        print()
        print("  next       htshare source <git-url>     (re-declare it, or fix the token)")
        return "", 1
    token = token_for(source)
    branch = str(source.get("branch") or DEFAULT_BRANCH)
    fetch_code, fetch_out = fetch_branch(root, str(source.get("url")), branch, token)
    distance = behind(root, source, token) if fetch_code == 0 else None
    print(f"  source     {source['url']} · {branch}"
          + (f" · clone {distance} commit(s) behind" if distance else "") if distance is not None
          else f"  source     {source['url']} · {branch} · behind: unknown (fetch failed)")
    if fetch_code != 0:
        print("  " + git_error("fetch", fetch_out, token).replace("\n", "\n  "))

    rows = [plan_for(root, group, name) for group, name in published(root)]
    in_sync = [row for row in rows if row["action"] == "skip"]
    differ = [row for row in rows if row["action"] == "update"]
    missing = [row for row in rows if row["action"] == "install"]
    local_only = sorted(set(mine) - {row["name"] for row in rows})
    print(f"  in source  {len(rows)} profile(s) · {len(in_sync)} in sync · "
          f"{len(differ)} differ · {len(missing)} not here")
    if local_only:
        print(f"  local only {', '.join(local_only)}")
    print()
    if differ or missing:
        print("  next       htshare import --pull --dry-run   what would change")
        print("             htshare import --pull             apply it")
    else:
        print("  next       htshare doctor                    who is out of sync, and why")
        print("             htshare export <profile> --push    publish a local change")
    return "", 0


def diff_profile(name: str) -> tuple[str, int]:
    """The files behind a 'differs (N+ N~ N-)' — the number alone leads nowhere."""
    source = load_source()
    if not source.get("url"):
        return "no source declared — a diff needs one to compare against", 2
    root, error = ensure_clone(source)
    if error:
        return error, 1
    group = group_of(root, name)
    if group is None:
        near = difflib.get_close_matches(name, [p for _, p in published(root)], n=1)
        hint = f" — did you mean '{near[0]}'?" if near else ""
        return (f"'{name}' is not in the source{hint}\n"
                f"  htshare export {name} --push   publishes it"), 1
    row = plan_for(root, group, name)
    if row["action"] == "skip":
        return f"{group}/{name}: in sync — nothing differs from the source", 0
    lines = [f"{group}/{name}: {row['where']}"]
    for mark, title, paths in (("+", "added here", row["added"]),
                               ("~", "changed here", row["changed"]),
                               ("-", "only in the source", row["removed"])):
        if not paths:
            continue
        lines.append(f"  {mark} {title} ({len(paths)}):")
        lines += [f"      {path}" for path in paths[:40]]
        if len(paths) > 40:
            lines.append(f"      … {len(paths) - 40} more")
    lines.append("  publish: htshare export " + name + " --push")
    return "\n".join(lines), 0


# ---------------------------------------------------------------- import, measured


def apply_plan(root: Path, rows: list[dict], assume_yes: bool, what: str) -> int:
    """Import what the plan says needs it, saying where it is as it goes."""
    todo = [row for row in rows if row["action"] != "skip"]
    if not todo:
        print(f"  nothing to do: {what} is in sync")
        return 0
    failed = 0
    for index, row in enumerate(todo, start=1):
        verb = "installing" if row["action"] == "install" else "updating"
        print(f"  [{index}/{len(todo)}] {verb} {row['group']}/{row['name']} …", flush=True)
        out = import_distribution(distribution_dir(root, row["group"], row["name"]), "",
                                  assume_yes)
        first = out.splitlines()[0] if out else "no output"
        print(f"        {first}")
        if out.startswith("REFUSED"):
            failed += 1
    print()
    print(f"  {len(todo) - failed} of {len(todo)} done"
          + (f" · {failed} refused" if failed else "")
          + (f" · {len(rows) - len(todo)} skipped (in sync)" if len(rows) > len(todo) else ""))
    return failed


def show_plan(rows: list[dict], dry_run: bool) -> None:
    width = max((len(row["name"]) for row in rows), default=8)
    for row in rows:
        mark = {"skip": "=", "update": "~", "install": "+"}[row["action"]]
        print(f"  {mark} {row['group']:6s} {row['name']:{width}s}  {row['where']}", flush=True)
    if dry_run:
        todo = [row for row in rows if row["action"] != "skip"]
        print()
        print(f"  {len(todo)} would change · {len(rows) - len(todo)} in sync — nothing was done")
