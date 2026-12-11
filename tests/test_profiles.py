"""The /profiles command, tested without Hermes: the distributions, the source and the auth."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("hermes_profiles", ROOT / "__init__.py")
profiles = importlib.util.module_from_spec(spec)
sys.modules["hermes_profiles"] = profiles
spec.loader.exec_module(profiles)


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
        said = profiles.handle_command(f"export payments --to {out}")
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
        said = profiles.handle_command(f"export payments --to {self.home / 'b'}")
        self.assertIn("REFUSED", said)
        self.assertIn("credentials", said)
        self.assertNotIn("github_pat_", said)

    def test_export_refuses_a_memory_that_carries_a_credential(self):
        home = self._profile()
        (home / "memories" / "MEMORY.md").write_text("token: ghp_FAKEFIXTURENOTAREALTOKEN0000\n")
        said = profiles.handle_command(f"export payments --to {self.home / 'b'}")
        self.assertIn("REFUSED", said)
        self.assertIn("credentials", said)

    def test_only_and_without_choose_what_leaves(self):
        self._profile()
        out = Path(self.home, "b")
        profiles.handle_command(f"export payments --to {out} --only memories")
        self.assertTrue((out / "payments" / "memories").is_dir())
        self.assertFalse((out / "payments" / "skills").exists())
        profiles.handle_command(f"export payments --to {out} --without skills")
        self.assertFalse((out / "payments" / "skills").exists())
        manifest = (out / "payments" / "distribution.yaml").read_text()
        self.assertNotIn("skills", manifest)

    def test_an_exclusion_survives_a_plain_export(self):
        self._profile()
        out = Path(self.home, "b")
        profiles.handle_command(f"export payments --to {out} --without skills")
        self.assertFalse((out / "payments" / "skills").exists())
        profiles.handle_command(f"export payments --to {out}")
        self.assertFalse((out / "payments" / "skills").exists(),
                         "the manifest is the contract: a plain run must not bring it back")
        profiles.handle_command(f"export payments --to {out} --only skills")
        self.assertTrue((out / "payments" / "skills").is_dir())

    def test_export_without_a_destination_names_the_way_out(self):
        self._profile()
        said = profiles.handle_command("export payments")
        self.assertIn("--to", said)
        self.assertIn("--push", said)

    def test_a_mistyped_profile_is_answered_with_the_closest_name(self):
        self._profile()
        said = profiles.handle_command(f"export payment --to {self.home / 'b'}")
        self.assertIn("did you mean 'payments'?", said)

    # --- import

    def test_import_installs_and_places_the_memories(self):
        self._profile("payments")
        out = Path(self.home, "b")
        profiles.handle_command(f"export payments --to {out}")
        self._fake_hermes()
        said = profiles.handle_command(f"import {out / 'payments'} --as copy")
        self.assertIn("installed", said)
        self.assertIn("1 memor", said)
        self.assertTrue((Path(self.home, "profiles", "copy", "memories", "MEMORY.md")).is_file())
        calls = self._calls()
        self.assertTrue(any("profile install" in call and "--name copy" in call for call in calls),
                        calls)

    def test_import_keeps_what_was_there_before(self):
        self._profile("payments")
        out = Path(self.home, "b")
        profiles.handle_command(f"export payments --to {out}")
        self._fake_hermes()
        profiles.handle_command(f"import {out / 'payments'} --as copy")
        said = profiles.handle_command(f"import {out / 'payments'} --as copy")
        self.assertIn("previous memories kept at", said)
        backups = list(Path(self.home, "profiles", "copy", "backups").glob("memories-*"))
        self.assertEqual(len(backups), 1)

    def test_import_refuses_something_that_is_not_a_distribution(self):
        said = profiles.handle_command(f"import {self.home}")
        self.assertIn("REFUSED", said)
        self.assertIn("distribution.yaml", said)

    # --- the source and the token

    def test_source_is_declared_read_and_cleared(self):
        self.assertIn("no source declared", profiles.handle_command("source"))
        profiles.handle_command("source https://github.com/o/r --branch main")
        said = profiles.handle_command("source")
        self.assertIn("https://github.com/o/r", said)
        profiles.handle_command("source off")
        self.assertIn("no source declared", profiles.handle_command("source"))

    def test_source_refuses_something_that_is_not_a_url(self):
        self.assertIn("does not look like a git URL", profiles.handle_command("source ./local"))

    def test_a_flag_without_a_value_is_named(self):
        for command, expected in (
            ("export payments --to", "--to needs a value"),
            ("export payments --only", "--only needs a value"),
            ("source https://github.com/o/r --branch", "--branch needs a value"),
            ("source https://github.com/o/r --token-env", "--token-env needs a value"),
            ("import x --as", "--as needs a value"),
        ):
            said = profiles.handle_command(command)
            self.assertIn(expected, said, command)
            self.assertIn("usage:", said, command)

    def test_the_token_rides_only_the_command_and_is_never_printed(self):
        self.assertEqual(profiles.authenticated("https://github.com/o/r.git", "abc"),
                         "https://x-access-token:abc@github.com/o/r.git")
        self.assertEqual(profiles.authenticated("file:///tmp/r.git", "abc"), "file:///tmp/r.git")
        profiles.handle_command("source https://github.com/o/r --token tok-xyz")
        said = profiles.handle_command("source")
        self.assertNotIn("tok-xyz", said)
        self.assertIn("0600", said)
        self.assertEqual(profiles.token_for(profiles.load_source()), "tok-xyz")

    def test_a_named_token_wins_and_is_not_printed(self):
        profiles.handle_command("source https://github.com/o/r --token stored --token-env T")
        with mock.patch.dict(os.environ, {"T": "fromenv"}):
            self.assertEqual(profiles.token_for(profiles.load_source()), "fromenv")
            said = profiles.handle_command("source")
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
        profiles.handle_command("source https://github.com/o/r --token stored")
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
        said = profiles.handle_command("--local")
        self.assertIn("payments", said)
        self.assertIn("billing", said)

    def test_help_documents_the_shape(self):
        said = profiles.handle_command("help")
        self.assertIn("/profiles export", said)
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
        profiles.handle_command(f"export payments --to {out}")
        self._fake_hermes()
        # first import: install
        profiles.handle_command(f"import {out / 'payments'} --as copy")
        # second import: the same profile now exists, so it must be an update
        said = profiles.handle_command(f"import {out / 'payments'} --as copy")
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
        profiles.handle_command(f"source file://{remote} --branch main")
        said = profiles.handle_command("check")
        self.assertIn("up to date", said, said)

        # something new in the source: one profile gains a file
        target = seed / "gsd" / "payments"
        target.mkdir(parents=True)
        (target / "distribution.yaml").write_text("name: payments\nversion: 0.1.0\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "add payments"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)

        said = profiles.handle_command("check")
        self.assertIn("behind origin/main by 1 commit", said, said)
        self.assertIn("payments", said, said)
        # a file outside a distribution is not a profile
        other = seed / "tools"
        other.mkdir()
        (other / "script.py").write_text("x\n")
        subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(seed), "commit", "-qm", "a tool"], check=True)
        subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "HEAD:main"], check=True)
        said = profiles.handle_command("check")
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
        profiles.handle_command(f"source file://{remote} --branch main")
        said = profiles.handle_command("import --pull")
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

        profiles.handle_command("source https://github.com/o/r --branch main --token sekrit")
        with mock.patch.object(profiles, "run_git", fake_git), \
                mock.patch.object(profiles, "ensure_clone", lambda source: (Path(self.home), "")):
            profiles.handle_command("check")
        fetch = [c for c in calls if c and c[0] == "fetch"]
        self.assertTrue(fetch, calls)
        self.assertIn("x-access-token:sekrit@github.com", fetch[0][1], fetch[0])
        self.assertTrue(any(c[:2] == ["update-ref", "refs/remotes/origin/main"] for c in calls), calls)


if __name__ == "__main__":
    unittest.main()
