"""The /profiles command, tested without Hermes: the distributions, the source and the auth."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
from importlib.machinery import SourceFileLoader
spec = importlib.util.spec_from_loader(
    "hermes_profiles", SourceFileLoader("hermes_profiles", str(ROOT / "bin" / "htshare")))
profiles = importlib.util.module_from_spec(spec)
sys.modules["hermes_profiles"] = profiles
spec.loader.exec_module(profiles)


def run_stream(command: str) -> tuple[str, int]:
    """The commands that print as they go: what they said, and their exit code."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        text, code = profiles.dispatch(command.split())
    return buffer.getvalue() + text, code


def run(command: str) -> str:
    """The command line, as the tests read it: the text it would print."""
    text, _ = profiles.dispatch(command.split())
    return text


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        os.environ["HERMES_REAL_HOME"] = self.tmp.name
        os.environ["HERMES_PROFILES_DIR"] = str(self.home / "profiles")
        os.environ.pop("HERMES_BIN", None)

    def tearDown(self):
        for key in ("HERMES_REAL_HOME", "HERMES_PROFILES_DIR", "HERMES_BIN", "GH_FAKE"):
            os.environ.pop(key, None)
        self.tmp.cleanup()

    def _profile(self, name="payments", with_memory=True):
        home = Path(self.home, "profiles", name)
        (home / "skills" / "software-development" / "one").mkdir(parents=True)
        (home / "SOUL.md").write_text("# SOUL\n")
        (home / "config.yaml").write_text("model: x\n")
        (home / "skills" / "software-development" / "one" / "SKILL.md").write_text("# skill\n")
        if with_memory:
            (home / "memories").mkdir()
            (home / "memories" / "MEMORY.md").write_text("# memory\n")
            (home / "memories" / "MEMORY.md.bak-old").write_text("# old\n")
            (home / "memories" / "USER.md.lock").write_text("")
        return home

    def _fake_hermes(self):
        binary = Path(self.home, "bin", "hermes")
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{self.home}/calls"\n'
            'name=""\n'
            'prev=""\n'
            'for a in "$@"; do\n'
            '  if [ "$prev" = "--name" ]; then name="$a"; fi\n'
            '  prev="$a"\n'
            "done\n"
            'if [ -n "$name" ]; then\n'
            '  mkdir -p "$HERMES_PROFILES_DIR/$name"\n'
            '  echo "# SOUL" > "$HERMES_PROFILES_DIR/$name/SOUL.md"\n'
            '  echo "model: x" > "$HERMES_PROFILES_DIR/$name/config.yaml"\n'
            '  printf "name: %s\\nversion: 0.1.0\\n" "$name" > "$HERMES_PROFILES_DIR/$name/distribution.yaml"\n'
            "fi\n"
            "exit 0\n")
        binary.chmod(0o755)
        os.environ["HERMES_BIN"] = str(binary)
        return binary

    def _calls(self):
        path = Path(self.home, "calls")
        return path.read_text().splitlines() if path.is_file() else []

    # --- what a profile carries

    def test_export_writes_a_distribution_hermes_can_read(self):
        self._profile()
        out = Path(self.home, "bundles")
        said = run(f"export payments --to {out}")
        self.assertIn("exported", said.lower() if "exported" in said.lower() else said)
        target = out / "payments"
        self.assertTrue((target / "distribution.yaml").is_file())
        self.assertTrue((target / "SOUL.md").is_file())
        self.assertTrue((target / "memories" / "MEMORY.md").is_file())
        # locks and old copies never travel
        self.assertFalse((target / "memories" / "MEMORY.md.bak-old").exists())
        self.assertFalse((target / "memories" / "USER.md.lock").exists())
        # memories are carried, never declared: the installer refuses that path
        manifest = (target / "distribution.yaml").read_text()
        self.assertNotIn("memories", manifest)
        self.assertIn("skills", manifest)

    def test_a_fine_grained_token_in_a_memory_is_refused(self):
        home = self._profile()
        (home / "memories" / "MEMORY.md").write_text(
            "gh api -H 'Authorization: Bearer github_pat_11ABCDEFG0abcdefghij_KLMNOPQRSTUV\n")
        said = run(f"export payments --to {self.home / 'b'}")
        self.assertIn("REFUSED", said)
        self.assertIn("credentials", said)
        self.assertNotIn("github_pat_", said)

    def test_export_refuses_a_memory_that_carries_a_credential(self):
        home = self._profile()
        (home / "memories" / "MEMORY.md").write_text("token: ghp_FAKEFIXTURENOTAREALTOKEN0000\n")
        said = run(f"export payments --to {self.home / 'b'}")
        self.assertIn("REFUSED", said)
        self.assertIn("credentials", said)

    def test_only_and_without_choose_what_leaves(self):
        self._profile()
        out = Path(self.home, "b")
        run(f"export payments --to {out} --only memories")
        self.assertTrue((out / "payments" / "memories").is_dir())
        self.assertFalse((out / "payments" / "skills").exists())
        run(f"export payments --to {out} --without skills")
        self.assertFalse((out / "payments" / "skills").exists())
        manifest = (out / "payments" / "distribution.yaml").read_text()
        self.assertNotIn("skills", manifest)

    def test_an_exclusion_survives_a_plain_export(self):
        self._profile()
        out = Path(self.home, "b")
        run(f"export payments --to {out} --without skills")
        self.assertFalse((out / "payments" / "skills").exists())
        run(f"export payments --to {out}")
        self.assertFalse((out / "payments" / "skills").exists(),
                         "the manifest is the contract: a plain run must not bring it back")
        run(f"export payments --to {out} --only skills --yes")
        self.assertTrue((out / "payments" / "skills").is_dir())

    def test_export_without_a_destination_names_the_way_out(self):
        self._profile()
        said = run("export payments")
        self.assertIn("--to", said)
        self.assertIn("--push", said)

    def test_a_mistyped_profile_is_answered_with_the_closest_name(self):
        self._profile()
        said = run(f"export payment --to {self.home / 'b'}")
        self.assertIn("did you mean 'payments'?", said)

    # --- import

    def test_import_installs_and_places_the_memories(self):
        self._profile("payments")
        out = Path(self.home, "b")
        run(f"export payments --to {out}")
        self._fake_hermes()
        said = run(f"import {out / 'payments'} --as copy --yes")
        self.assertIn("installed", said)
        self.assertIn("1 memor", said)
        self.assertTrue((Path(self.home, "profiles", "copy", "memories", "MEMORY.md")).is_file())
        calls = self._calls()
        self.assertTrue(any("profile install" in call and "--name copy" in call for call in calls),
                        calls)

    def test_import_keeps_what_was_there_before(self):
        self._profile("payments")
        out = Path(self.home, "b")
        run(f"export payments --to {out}")
        self._fake_hermes()
        run(f"import {out / 'payments'} --as copy")
        said = run(f"import {out / 'payments'} --as copy --yes")
        self.assertIn("previous memories kept at", said)
        backups = list(Path(self.home, "profiles", "copy", "backups").glob("memories-*"))
        self.assertEqual(len(backups), 1)

    def test_import_refuses_something_that_is_not_a_distribution(self):
        said = run(f"import {self.home}")
        self.assertIn("REFUSED", said)
        self.assertIn("distribution.yaml", said)

    # --- the source and the token

    def test_source_is_declared_read_and_cleared(self):
        self.assertIn("no source declared", run("source"))
        run("source https://github.com/o/r --branch main")
        said = run("source")
        self.assertIn("https://github.com/o/r", said)
        run("source off")
        self.assertIn("no source declared", run("source"))

    def test_source_refuses_something_that_is_not_a_url(self):
        self.assertIn("does not look like a git URL", run("source ./local"))

    def test_a_flag_without_a_value_is_named(self):
        for command, expected in (
            ("export payments --to", "--to needs a value"),
            ("export payments --only", "--only needs a value"),
            ("source https://github.com/o/r --branch", "--branch needs a value"),
            ("source https://github.com/o/r --token-env", "--token-env needs a value"),
            ("import x --as", "--as needs a value"),
        ):
            said = run(command)
            self.assertIn(expected, said, command)
            self.assertIn("usage:", said, command)

    def test_the_token_rides_only_the_command_and_is_never_printed(self):
        self.assertEqual(profiles.authenticated("https://github.com/o/r.git", "abc"),
                         "https://x-access-token:abc@github.com/o/r.git")
        self.assertEqual(profiles.authenticated("file:///tmp/r.git", "abc"), "file:///tmp/r.git")
        run("source https://github.com/o/r --token tok-xyz")
        said = run("source")
        self.assertNotIn("tok-xyz", said)
        self.assertIn("0600", said)
        self.assertEqual(profiles.token_for(profiles.load_source()), "tok-xyz")

    def test_a_named_token_wins_and_is_not_printed(self):
        run("source https://github.com/o/r --token stored --token-env T")
        with mock.patch.dict(os.environ, {"T": "fromenv"}):
            self.assertEqual(profiles.token_for(profiles.load_source()), "fromenv")
            said = run("source")
            self.assertNotIn("fromenv", said)
            self.assertIn("(set)", said)

    def test_a_signed_in_gh_is_used_when_nothing_is_declared(self):
        binary = Path(self.home, "ghbin")
        binary.mkdir()
        script = binary / "gh"
        script.write_text("#!/bin/sh\necho tok-from-gh\n")
        script.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": str(binary) + os.pathsep + os.environ.get("PATH", "")}):
            self.assertEqual(profiles.gh_token(), "tok-from-gh")
            self.assertEqual(profiles.token_for({}), "tok-from-gh")
        run("source https://github.com/o/r --token stored")
        with mock.patch.dict(os.environ, {"PATH": str(binary) + os.pathsep + os.environ.get("PATH", "")}):
            self.assertEqual(profiles.token_for(profiles.load_source()), "stored")

    def test_a_failed_git_names_the_permission_the_action_needs(self):
        self.assertIn("write access", profiles.git_error("push", "denied", ""))
        self.assertIn("read access", profiles.git_error("pull", "denied", ""))
        said = profiles.git_error("push", "fatal: https://x-access-token:abc@github.com", "abc")
        self.assertNotIn("abc", said)

    # --- listing

    def test_local_listing_shows_this_machine(self):
        self._profile("payments")
        self._profile("billing")
        said = run("--local")
        self.assertIn("payments", said)
        self.assertIn("billing", said)

    def test_help_documents_the_shape(self):
        said = run("help")
        self.assertIn("htshare export", said)
        self.assertIn("needs read", said)



    # --- where the machine keeps things

    def test_hermes_home_may_be_the_data_home_itself(self):
        """A container sets HERMES_HOME to the data home; a profile's parent is not that."""
        data = Path(self.home, "data")
        (data / "profiles" / "p1").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(data)}):
            os.environ.pop("HERMES_REAL_HOME", None)
            os.environ.pop("HERMES_PROFILES_DIR", None)
            self.assertEqual(profiles.data_home(), data)
            self.assertEqual(profiles.profiles_dir(), data / "profiles")

    def test_hermes_home_may_be_a_profile_inside_the_data_home(self):
        data = Path(self.home, "data")
        (data / "profiles" / "p1").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(data / "profiles" / "p1")}):
            os.environ.pop("HERMES_REAL_HOME", None)
            os.environ.pop("HERMES_PROFILES_DIR", None)
            self.assertEqual(profiles.data_home(), data)

    def test_with_only_home_set_it_still_finds_the_profiles_dir(self):
        data = Path(self.home, "data")
        (data / "profiles").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(data)}):
            os.environ.pop("HERMES_REAL_HOME", None)
            os.environ.pop("HERMES_HOME", None)
            self.assertEqual(profiles.data_home(), data)



    def test_an_existing_profile_is_updated_not_installed_again(self):
        self._profile("payments")
        out = Path(self.home, "b")
        run(f"export payments --to {out}")
        self._fake_hermes()
        # first import: install
        run(f"import {out / 'payments'} --as copy")
        # second import: the same profile now exists, so it must be an update
        said = run(f"import {out / 'payments'} --as copy --yes")
        self.assertIn("updated", said)
        calls = self._calls()
        self.assertTrue(any("profile update copy" in call for call in calls), calls)
        self.assertEqual(sum(1 for call in calls if "profile install" in call), 1, calls)



    # --- is there anything new in the source?

    def _repo_with_one_commit(self):
        remote = Path(self.home, "remote.git")
        seed = Path(self.home, "seed")
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@localhost")):
            subprocess.run(["git", "-C", str(seed), "config", key, value], check=True)
        (seed / "README.md").write_text("x\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "start"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)
        return remote, seed

    def test_check_says_up_to_date_then_behind(self):
        remote, seed = self._repo_with_one_commit()
        run(f"source file://{remote} --branch main")
        said = run("check")
        self.assertIn("up to date", said, said)

        # something new in the source: one profile gains a file
        target = seed / "gsd" / "payments"
        target.mkdir(parents=True)
        (target / "distribution.yaml").write_text("name: payments\nversion: 0.1.0\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "add payments"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)

        said = run("check")
        self.assertIn("behind origin/main by 1 commit", said, said)
        self.assertIn("payments", said, said)
        # a file outside a distribution is not a profile
        other = seed / "tools"
        other.mkdir()
        (other / "script.py").write_text("x\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "a tool"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)
        said = run("check")
        self.assertNotIn("script.py", said, said)
        self.assertIn("import --pull", said, said)



    def test_import_pull_with_no_name_brings_everything(self):
        remote = Path(self.home, "remote.git")
        seed = Path(self.home, "seed")
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@localhost")):
            subprocess.run(["git", "-C", str(seed), "config", key, value], check=True)
        for name in ("alpha", "beta"):
            target = seed / "gsd" / name
            (target / "memories").mkdir(parents=True)
            (target / "distribution.yaml").write_text(
                f"name: {name}\nversion: 0.1.0\ndistribution_owned:\n  - SOUL.md\n")
            (target / "SOUL.md").write_text(f"# {name}\n")
            (target / "memories" / "MEMORY.md").write_text(f"# memory {name}\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "two bundles"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)

        self._fake_hermes()
        run(f"source file://{remote} --branch main")
        said, _ = run_stream("import --pull")
        self.assertIn("2 distribution(s)", said, said)
        self.assertIn("'alpha' installed", said, said)
        self.assertIn("'beta' installed", said, said)



    def test_the_check_fetches_with_the_sources_credential(self):
        calls = []

        def fake_git(args, cwd, timeout=None):
            calls.append(list(args))
            if args and args[0] == "rev-list":
                return (0, "0")
            return (0, "")

        run("source https://github.com/o/r --branch main --token sekrit")
        with mock.patch.object(profiles, "run_git", fake_git), \
                mock.patch.object(profiles, "ensure_clone", lambda source: (Path(self.home), "")):
            run("check")
        fetch = [c for c in calls if c and c[0] == "fetch"]
        self.assertTrue(fetch, calls)
        self.assertIn("x-access-token:sekrit@github.com", fetch[0][1], fetch[0])
        self.assertTrue(any(c[:2] == ["update-ref", "refs/remotes/origin/main"] for c in calls), calls)



    # --- the wizard and the doctor

    def _repo_with_one_distribution(self):
        repo = self.home / "tooling-repo"
        dist = repo / "gsd" / "p1"
        dist.mkdir(parents=True)
        (dist / "distribution.yaml").write_text("name: p1\nversion: 0.1.0\ndistribution_owned:\n"
                                                "  - SOUL.md\n  - config.yaml\n")
        (dist / "SOUL.md").write_text("soul\n")
        (dist / "config.yaml").write_text("model: x\n")
        (dist / "memories").mkdir()
        (dist / "memories" / "MEMORY.md").write_text("m\n")
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=X", "-c", "user.email=x@localhost",
                        "commit", "-qm", "d"], check=True)
        return repo

    def test_install_refuses_without_hermes(self):
        with mock.patch.object(profiles, "hermes_binary", return_value=""):
            said = run("install --source /tmp/x")
        self.assertIn("hermes was not found", said)

    def test_install_declares_the_source_and_imports(self):
        repo = self._repo_with_one_distribution()
        calls = []
        with mock.patch.object(profiles, "hermes_binary", return_value="/usr/bin/hermes"), \
             mock.patch.object(profiles, "import_distribution",
                               side_effect=lambda d, n, *a: calls.append(d) or "p1 installed"):
            profiles.install(str(repo), "", "", "", "all", False)
        self.assertEqual([d.name for d in calls], ["p1"])
        self.assertEqual(profiles.load_source()["url"], str(repo))

    def test_install_filters_the_named_profile(self):
        repo = self._repo_with_one_distribution()
        calls = []
        with mock.patch.object(profiles, "hermes_binary", return_value="/usr/bin/hermes"), \
             mock.patch.object(profiles, "import_distribution",
                               side_effect=lambda d, n, *a: calls.append(d) or "ok"):
            profiles.install(str(repo), "", "", "", "nope", False)
        self.assertEqual(calls, [])

    def test_install_can_skip_the_import_entirely(self):
        repo = self._repo_with_one_distribution()
        calls = []
        with mock.patch.object(profiles, "hermes_binary", return_value="/usr/bin/hermes"), \
             mock.patch.object(profiles, "import_distribution",
                               side_effect=lambda d, n, *a: calls.append(d) or "ok"), \
             mock.patch.object(profiles, "self_install", return_value=(True, "x")), \
             mock.patch.object(profiles, "tool_checkout", return_value=self.home / "tool"):
            text, code = profiles.install(str(repo), "", "", "", "none", True)
        self.assertEqual(calls, [])
        self.assertEqual(code, 0)
        self.assertIn("imports nothing", text)
        self.assertIn("not cloned", text)

    def test_install_lists_what_the_source_holds_when_the_name_is_wrong(self):
        repo = self._repo_with_one_distribution()
        with mock.patch.object(profiles, "hermes_binary", return_value="/usr/bin/hermes"):
            _, code = profiles.install(str(repo), "", "", "", "nope", False)
        self.assertEqual(code, 2)

    def _doctor(self) -> tuple[str, int]:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            text, code = profiles.dispatch(["doctor"])
        return buffer.getvalue() + text, code

    def test_doctor_reports_a_profile_missing_from_this_machine(self):
        repo = self._repo_with_one_distribution()
        profiles.save_source({"url": str(repo), "branch": "main"})
        text, _ = self._doctor()
        self.assertIn("not on this machine", text)

    def test_doctor_flags_a_profile_without_soul(self):
        repo = self._repo_with_one_distribution()
        profiles.save_source({"url": str(repo), "branch": "main"})
        home = profiles.profiles_dir() / "p1"
        home.mkdir(parents=True)
        (home / "distribution.yaml").write_text("name: p1\n")
        (home / "config.yaml").write_text("model: x\n")
        text, code = self._doctor()
        self.assertIn("missing SOUL.md", text)
        self.assertEqual(code, 1)

    def test_the_tool_installs_itself_where_commands_live(self):
        target = self.home / "bins"
        ok, detail = profiles.self_install(target)
        self.assertTrue(ok, detail)
        self.assertTrue((target / "htshare").is_file())
        self.assertTrue(os.access(target / "htshare", os.X_OK))


    # --- a name that already exists is a decision, not a detail

    def test_import_over_an_existing_profile_is_refused_without_yes(self):
        self._profile()
        out = self.home / "bundles"
        run(f"export payments --to {out}")
        # a profile that already exists here, as a previous install would have left it
        target = profiles.profiles_dir() / "copy" / "SOUL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("mine, not the source's\n")
        before = target.read_text()
        said = run(f"import {out / 'payments'} --as copy")
        self.assertIn("REFUSED", said)
        self.assertIn("--yes", said)
        self.assertEqual(target.read_text(), before)

    def test_export_over_an_existing_directory_is_refused_without_yes(self):
        self._profile()
        out = self.home / "bundles"
        run(f"export payments --to {out}")
        marker = out / "payments" / "SOUL.md"
        before = marker.read_text()
        marker.write_text("edited by hand\n")
        said = run(f"export payments --to {out}")
        self.assertIn("REFUSED", said)
        self.assertIn("--yes", said)
        self.assertEqual(marker.read_text(), "edited by hand\n")
        run(f"export payments --to {out} --yes")
        self.assertNotEqual(marker.read_text(), "edited by hand\n")


    # --- the view that guides, and the import that measures before it acts

    def _source_with_two(self):
        """A source holding alpha (mirrored here) and beta (absent here)."""
        remote = Path(self.home, "remote2.git")
        seed = Path(self.home, "seed2")
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@localhost")):
            subprocess.run(["git", "-C", str(seed), "config", key, value], check=True)
        for name in ("alpha", "beta"):
            target = seed / "gsd" / name
            target.mkdir(parents=True)
            (target / "distribution.yaml").write_text(
                f"name: {name}\nversion: 0.1.0\ndistribution_owned:\n  - SOUL.md\n")
            (target / "SOUL.md").write_text(f"# {name}\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "two"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)
        run(f"source file://{remote} --branch main")
        # alpha lives here, byte for byte as the source has it
        local = profiles.profiles_dir() / "alpha"
        local.mkdir(parents=True)
        (local / "distribution.yaml").write_text(
            "name: alpha\nversion: 0.1.0\ndistribution_owned:\n  - SOUL.md\n")
        (local / "SOUL.md").write_text("# alpha\n")
        return remote

    def test_status_names_the_next_command(self):
        self._source_with_two()
        text, code = run_stream("status")
        self.assertEqual(code, 0)
        self.assertIn("in source", text)
        self.assertIn("1 in sync", text)
        self.assertIn("htshare import --pull", text)

    def test_diff_shows_the_files_behind_the_count(self):
        self._source_with_two()
        local = profiles.profiles_dir() / "alpha" / "SOUL.md"
        local.write_text("# alpha, edited here\n")
        text, code = run_stream("diff alpha")
        self.assertEqual(code, 0)
        self.assertIn("changed here (1)", text)
        self.assertIn("SOUL.md", text)

    def test_import_pull_dry_run_changes_nothing(self):
        remote = self._source_with_two()
        before = subprocess.run(["git", "-C", str(remote), "rev-list", "--all", "--count"],
                                capture_output=True, text=True).stdout.strip()
        calls = []
        with mock.patch.object(profiles, "import_distribution",
                               side_effect=lambda *a: calls.append(a) or "ok"):
            text, code = run_stream("import --pull --dry-run")
        self.assertEqual(calls, [])
        self.assertIn("nothing was done", text)
        self.assertEqual(code, 0)
        self.assertTrue(before)

    def test_import_pull_skips_what_is_in_sync(self):
        self._source_with_two()
        calls = []
        with mock.patch.object(profiles, "import_distribution",
                               side_effect=lambda d, n, *a: calls.append(d.name) or "ok"):
            text, _ = run_stream("import --pull")
        self.assertEqual(calls, ["beta"], text)
        self.assertIn("skipped (in sync)", text)

    def test_plan_marks_what_is_missing_or_changed(self):
        self._source_with_two()
        run_stream("status")                      # the clone is made on first use
        root = profiles.source_dir(profiles.load_source())
        plan = profiles.plan_for(root, "gsd", "alpha")
        self.assertEqual(plan["action"], "skip")
        plan = profiles.plan_for(root, "gsd", "beta")
        self.assertEqual(plan["action"], "install")


    # --- watch: opt-in, and it never says "export" when the source is the one that moved

    def test_watch_is_off_until_it_is_turned_on(self):
        text, _ = run_stream("watch check")
        self.assertIn("watch is off", text)
        self.assertIn("htshare watch on", text)

    def test_watching_a_profile_records_its_baseline(self):
        self._source_with_two()
        run_stream("status")
        text, _ = run_stream("watch alpha")
        self.assertIn("watching: alpha", text)
        data = profiles.load_watch()
        self.assertTrue(data["enabled"])
        self.assertIn("alpha", data["profiles"])
        self.assertTrue(data["profiles"]["alpha"]["baseline"])
        text, code = run_stream("watch check")
        self.assertIn("in sync", text)
        self.assertEqual(code, 0)

    def test_watch_ignores_what_the_distribution_never_carries(self):
        self._source_with_two()
        run_stream("status")
        run_stream("watch alpha")
        # a cron job lives in the profile and never travels in a distribution
        (profiles.profiles_dir() / "alpha" / "cron").mkdir(exist_ok=True)
        (profiles.profiles_dir() / "alpha" / "cron" / "jobs.json").write_text("[]")
        text, code = run_stream("watch check")
        self.assertIn("in sync", text)
        self.assertEqual(code, 0)

    def test_a_local_edit_is_named_and_export_is_suggested(self):
        self._source_with_two()
        run_stream("status")
        run_stream("watch alpha")
        (profiles.profiles_dir() / "alpha" / "SOUL.md").write_text("# alpha, edited\n")
        text, code = run_stream("watch check")
        self.assertIn("differs (0+ 1~ 0-) — you changed it here", text)
        self.assertIn("htshare export alpha --push", text)
        self.assertEqual(code, 1)

    def test_a_source_edit_suggests_import_not_export(self):
        self._source_with_two()
        run_stream("status")
        run_stream("watch alpha")
        root = profiles.source_dir(profiles.load_source())
        (root / "gsd" / "alpha" / "SOUL.md").write_text("# alpha, changed upstream\n")
        text, _ = run_stream("watch check")
        self.assertIn("the source changed", text)
        self.assertIn("htshare import --pull alpha", text)
        self.assertIn("or export to overwrite", text)

    def test_when_both_moved_it_refuses_to_choose(self):
        self._source_with_two()
        run_stream("status")
        run_stream("watch alpha")
        (profiles.profiles_dir() / "alpha" / "SOUL.md").write_text("# mine\n")
        root = profiles.source_dir(profiles.load_source())
        (root / "gsd" / "alpha" / "SOUL.md").write_text("# theirs\n")
        text, _ = run_stream("watch check")
        self.assertIn("both sides changed", text)
        self.assertIn("htshare diff alpha, then choose", text)

    def test_a_reconciled_profile_goes_back_to_unchanged(self):
        self._source_with_two()
        run_stream("status")
        run_stream("watch alpha")
        (profiles.profiles_dir() / "alpha" / "SOUL.md").write_text("# mine\n")
        # what a successful export does: the source now holds it too, and the baseline moves
        root = profiles.source_dir(profiles.load_source())
        (root / "gsd" / "alpha" / "SOUL.md").write_text("# mine\n")
        data = profiles.load_watch()
        profiles.set_baseline(data, "alpha")
        profiles.save_watch(data)
        text, _ = run_stream("watch check")
        self.assertIn("in sync", text)

    def test_unmarking_keeps_the_switch_on(self):
        self._source_with_two()
        run_stream("watch alpha")
        text, _ = run_stream("watch --none alpha")
        self.assertIn("unmarked: alpha", text)
        self.assertTrue(profiles.load_watch()["enabled"])


    def test_watch_does_not_work_without_a_source(self):
        self._profile()
        text, code = run_stream("watch payments")
        self.assertIn("watch needs a declared source", text)
        self.assertEqual(code, 2)
        self.assertFalse(profiles.load_watch()["enabled"])
        self.assertEqual(profiles.load_watch()["profiles"], {})
        text, code = run_stream("watch on")
        self.assertIn("watch needs a declared source", text)
        self.assertEqual(code, 2)

    def test_watch_check_without_a_source_says_it_cannot_run(self):
        text, code = run_stream("watch check")
        self.assertIn("watch is off", text)


    def test_status_reports_the_machine_and_not_only_the_source(self):
        self._source_with_two()
        text, code = run_stream("status")
        self.assertEqual(code, 0)
        for field in ("hermes", "tool", "profiles", "source", "clone", "in source",
                      "watch", "next"):
            self.assertIn(field, text, text)

    def test_bare_htshare_and_status_say_the_same_thing(self):
        self._source_with_two()
        bare, _ = run_stream("")
        named, _ = run_stream("status")
        self.assertEqual(bare.split("\n")[0], named.split("\n")[0])
        self.assertIn("in source", bare)


    # --- the installer that does not assume an empty machine

    def test_help_never_executes_the_verb(self):
        text, code = profiles.dispatch(["install", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("htshare install", text)
        self.assertFalse(profiles.source_path().exists())
        text, code = profiles.dispatch(["--help"])
        self.assertEqual(code, 0)

    def test_tool_only_places_the_command_and_touches_nothing_else(self):
        self._profile()
        before = profiles.source_path()
        with mock.patch.object(profiles, "self_install", return_value=(True, "/bins/htshare")), \
             mock.patch.object(profiles, "tool_checkout", return_value=self.home / "tool"), \
             mock.patch.object(profiles, "run_git", return_value=(0, "")):
            text, code = profiles.dispatch(["install", "--tool-only"])
        self.assertEqual(code, 0)
        self.assertIn("untouched", text)
        self.assertIn("/bins/htshare", text)
        self.assertFalse(before.exists())

    def test_tool_only_needs_no_hermes_and_no_source(self):
        with mock.patch.object(profiles, "hermes_binary", return_value=""), \
             mock.patch.object(profiles, "self_install", return_value=(True, "x")), \
             mock.patch.object(profiles, "tool_checkout", return_value=self.home / "tool"), \
             mock.patch.object(profiles, "run_git", return_value=(0, "")):
            text, code = profiles.dispatch(["install", "--tool-only"])
        self.assertEqual(code, 0)
        self.assertIn("not found (the tool still installs)", text)

    def test_doctor_names_which_checkout_is_which(self):
        self._source_with_two()
        text, _ = self._doctor()
        self.assertIn("tool clone", text)
        self.assertIn("source clone", text)
        self.assertNotIn("  checkout ", text)

    def test_a_home_that_is_not_the_data_home_is_said_out_loud(self):
        os.environ["HERMES_REAL_HOME"] = str(self.home / "elsewhere")
        (self.home / "elsewhere").mkdir(exist_ok=True)
        note = profiles.home_note()
        if Path.home() != Path(self.home / "elsewhere"):
            self.assertIn("HOME is", note)
            self.assertIn("the data home is", note)


    # --- freshness of the binary itself, and a shape a program can read

    def _cache(self, behind=2):
        profiles.write_update_cache({"checked_at": time.time(), "branch": "main",
                                     "running": "aaaa111", "remote": "bbbb222",
                                     "behind": behind})

    def test_the_cache_lives_in_this_tools_own_directory(self):
        self.assertEqual(profiles.update_cache_path(),
                         self.home / "hermes-teamshare" / "update.json")
        self._cache(2)
        data = profiles.read_update_cache()
        self.assertEqual(set(data), {"checked_at", "branch", "running", "remote", "behind"})
        self.assertEqual(data["behind"], 2)

    def test_a_stale_binary_says_so_on_any_read(self):
        self._cache(2)
        said = profiles.update_notice()
        self.assertIn("note: htshare aaaa111 is 2 commit(s) behind origin/main", said)
        self.assertIn("htshare update", said)

    def test_no_measurement_means_no_noise(self):
        self.assertEqual(profiles.update_notice(), "")

    def test_brief_is_short_fixed_and_deterministic(self):
        self._source_with_two()
        text, code = run_stream("brief")
        self.assertEqual(code, 0)
        lines = text.strip().splitlines()
        self.assertLessEqual(len(lines), 10, text)
        self.assertTrue(lines[0].startswith("htshare "), lines[0])
        for prefix in ("profiles ", "source ", "watch ", "next "):
            self.assertTrue(any(line.startswith(prefix) for line in lines), (prefix, text))

    def test_brief_strict_fails_when_the_binary_is_behind(self):
        self._source_with_two()
        self._cache(3)
        text, code = run_stream("brief --strict")
        self.assertIn("behind 3", text)
        self.assertEqual(code, 1)
        text, code = run_stream("brief")
        self.assertEqual(code, 0)

    def test_status_json_is_fields_not_prose(self):
        self._source_with_two()
        text, code = run_stream("status --json")
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertIn("rev", data["tool"])
        self.assertIn("on_path", data["tool"])
        self.assertEqual(data["source"]["branch"], "main")
        self.assertIn(data["source"]["token"], {"gh", "none", "stored"})
        states = {row["name"]: row["state"] for row in data["profiles"]}
        self.assertEqual(states["alpha"], "in sync")
        self.assertEqual(states["beta"], "not here")
        self.assertTrue(data["next"])

    def test_doctor_strict_turns_behind_into_a_gate(self):
        self._source_with_two()
        run_stream("status")                      # the clone is made on first use
        # a profile with nothing missing, so the only possible problem is being behind
        root = profiles.source_dir(profiles.load_source())
        for home in (profiles.profiles_dir() / "alpha", root / "gsd" / "alpha"):
            (home / "config.yaml").write_text("model: x\n")
        self._cache(1)
        with mock.patch.object(profiles, "measure_behind", return_value=None):
            _, code = profiles.dispatch(["doctor", "--strict"])
        self.assertEqual(code, 1)
        with mock.patch.object(profiles, "measure_behind", return_value=None):
            self._cache(0)
            _, code = profiles.dispatch(["doctor", "--strict"])
        self.assertEqual(code, 0)


    # --- publishing what differs, all at once

    def test_push_publishes_only_what_differs(self):
        self._source_with_two()
        run_stream("status")
        # a local edit is what publishing is for
        (profiles.profiles_dir() / "alpha" / "SOUL.md").write_text("# alpha, edited here\n")
        published = []
        with mock.patch.object(profiles, "export_profile",
                               side_effect=lambda name, *a, **k: published.append(name) or "ok"):
            text, code = run_stream("push --yes")
        self.assertEqual(published, ["alpha"], text)
        self.assertEqual(code, 0)

    def test_push_dry_run_publishes_nothing(self):
        self._source_with_two()
        run_stream("status")
        (profiles.profiles_dir() / "alpha" / "SOUL.md").write_text("# alpha, edited here\n")
        published = []
        with mock.patch.object(profiles, "export_profile",
                               side_effect=lambda name, *a, **k: published.append(name) or "ok"):
            text, code = run_stream("push --dry-run")
        self.assertEqual(published, [])
        self.assertIn("nothing was done", text)
        self.assertEqual(code, 0)

    def test_push_needs_a_source(self):
        self._profile()
        text, code = run_stream("push")
        self.assertIn("no source declared", text)
        self.assertEqual(code, 2)

    def test_push_names_profiles_that_are_not_in_the_source(self):
        self._source_with_two()
        run_stream("status")
        self._profile(name="local-only")
        text, _ = run_stream("push --dry-run")
        self.assertIn("not in the source — needs --group", text)


    # --- explained differences are not sync failures

    def _declare_more(self, *entries):
        """The manifest decides what travels: declare config.yaml and skills for these tests."""
        root = profiles.source_dir(profiles.load_source())
        for home in (profiles.profiles_dir() / "alpha", root / "gsd" / "alpha"):
            (home / "distribution.yaml").write_text(
                "name: alpha\nversion: 0.1.0\ndistribution_owned:\n"
                + "".join(f"  - {entry}\n" for entry in ("SOUL.md", *entries)))

    def test_a_config_only_difference_is_named_and_not_counted_as_differ(self):
        self._source_with_two()
        run_stream("status")
        self._declare_more("config.yaml")
        local = profiles.profiles_dir() / "alpha" / "config.yaml"
        local.write_text("model: x\nplugins:\n  enabled:\n    - something-local\n")
        root = profiles.source_dir(profiles.load_source())
        (root / "gsd" / "alpha" / "config.yaml").write_text("model: x\n")
        row = profiles.plan_for(root, "gsd", "alpha")
        self.assertTrue(row["only_config"], row)
        self.assertIn("config kept by hermes", row["where"])
        text, _ = run_stream("status")
        self.assertIn("kept/extra", text)

    def test_extra_local_skills_are_named_and_do_not_raise_the_alarm(self):
        self._source_with_two()
        run_stream("status")
        self._declare_more("skills")
        run_stream("watch alpha")
        extra = profiles.profiles_dir() / "alpha" / "skills" / "local-only-skill"
        extra.mkdir(parents=True)
        (extra / "SKILL.md").write_text("# mine\n")
        row = profiles.plan_for(profiles.source_dir(profiles.load_source()), "gsd", "alpha")
        self.assertTrue(row["only_extras"], row)
        self.assertIn("extra here", row["where"])
        text, code = run_stream("watch check")
        self.assertIn("extra here", text)
        self.assertEqual(code, 0)


    def test_extras_and_a_kept_config_coexist_without_reading_as_differ(self):
        self._source_with_two()
        run_stream("status")
        self._declare_more("config.yaml", "skills")
        local = profiles.profiles_dir() / "alpha"
        (local / "config.yaml").write_text("model: x\nplugins:\n  enabled:\n    - local\n")
        (profiles.source_dir(profiles.load_source()) / "gsd" / "alpha" / "config.yaml").write_text(
            "model: x\n")
        extra = local / "skills" / "local-only-skill"
        extra.mkdir(parents=True)
        (extra / "SKILL.md").write_text("# mine\n")
        run_stream("watch alpha")
        row = profiles.plan_for(profiles.source_dir(profiles.load_source()), "gsd", "alpha")
        self.assertFalse(row["real_change"], row)
        self.assertTrue(row["explained"], row)
        self.assertIn("config kept by hermes", row["where"])
        self.assertIn("extra here", row["where"])
        text, code = run_stream("watch check")
        self.assertEqual(code, 0, text)
        self.assertIn("config kept by hermes", text)


    # --- one directory per tool, moved on purpose

    def test_migrate_moves_into_the_tool_directory(self):
        self._profile()
        old_source = self.home / "profiles-source.json"
        old_source.write_text('{"url": "https://example.invalid/x", "branch": "main"}')
        old_watch = self.home / "profiles-watch.json"
        old_watch.write_text('{"enabled": false, "profiles": {}}')
        text, code = run_stream("migrate --dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(old_source.exists())          # a rehearsal moves nothing
        text, code = run_stream("migrate")
        self.assertEqual(code, 0, text)
        self.assertFalse(old_source.exists())
        self.assertTrue((self.home / "hermes-teamshare" / "source.json").exists())
        self.assertTrue((self.home / "hermes-teamshare" / "watch.json").exists())
        self.assertEqual(profiles.load_source()["url"], "https://example.invalid/x")

    def test_migrate_refuses_when_the_destination_exists(self):
        (self.home / "hermes-teamshare").mkdir()
        (self.home / "hermes-teamshare" / "source.json").write_text("{}")
        (self.home / "profiles-source.json").write_text('{"url": "x"}')
        text, code = run_stream("migrate")
        self.assertEqual(code, 1)
        self.assertIn("already there", text)
        self.assertTrue((self.home / "profiles-source.json").exists())

    def test_reads_fall_back_to_the_old_path_before_migrating(self):
        (self.home / "profiles-source.json").write_text('{"url": "https://example.invalid/old"}')
        self.assertEqual(profiles.load_source()["url"], "https://example.invalid/old")

if __name__ == "__main__":
    unittest.main()
