# ---------------------------------------------------------------- publishing, measured


def push_all(assume_yes: bool = False, dry_run: bool = False, only: str = "") -> tuple[str, int]:
    """Publish every profile that differs from the source — the mirror of `import --pull`.

    Publishing one profile at a time is how a change gets forgotten. This measures all of them with
    the same comparison `doctor` uses, publishes only the ones that differ, and says where it is
    while it works.
    """
    source = load_source()
    if not source.get("url"):
        return ("no source declared — nothing to publish to\n"
                "  declare one: htshare source <git-url>"), 2
    root, error = ensure_clone(source)
    if error:
        return error, 1

    wanted = [part.strip() for part in only.split(",") if part.strip()] if only else local_profiles()
    unknown = [name for name in wanted if not (profiles_dir() / name).is_dir()]
    if unknown:
        return f"no such profile here: {', '.join(unknown)}", 2

    rows = []
    for name in wanted:
        group = group_of(root, name)
        if group is None:
            rows.append({"name": name, "group": "", "state": "not in the source — needs --group",
                         "action": "skip"})
            continue
        row = plan_for(root, group, name)
        rows.append({"name": name, "group": group,
                     "state": "in sync" if row["action"] == "skip" else row["where"],
                     "action": row["action"]})
    todo = [row for row in rows if row["action"] != "skip"]

    width = max((len(row["name"]) for row in rows), default=8)
    for row in rows:
        mark = "=" if row["action"] == "skip" else "→"
        print(f"  {mark} {row['group'] or '-':6s} {row['name']:{width}s}  {row['state']}",
              flush=True)
    if not todo:
        print()
        print("  nothing to publish: every profile matches the source")
        return "", 0
    if dry_run:
        print()
        print(f"  {len(todo)} would be published · {len(rows) - len(todo)} in sync — "
              f"nothing was done")
        return "", 0

    print()
    failed = 0
    for index, row in enumerate(todo, start=1):
        print(f"  [{index}/{len(todo)}] publishing {row['group']}/{row['name']} …", flush=True)
        out = export_profile(row["name"], row["group"], [], [], "", True, False, assume_yes)
        first = out.splitlines()[0] if out else "no output"
        print(f"        {first}")
        if out.startswith("REFUSED"):
            failed += 1
    print()
    print(f"  {len(todo) - failed} of {len(todo)} published"
          + (f" · {failed} refused" if failed else "")
          + (f" · {len(rows) - len(todo)} skipped (in sync)" if len(rows) > len(todo) else ""))
    return "", (1 if failed else 0)
