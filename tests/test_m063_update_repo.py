"""M-063: the signed bundles can come from a repository other than the program's own.

When the program's repository turns private, the «تحديث» button must keep finding the signed bundles in a separate
public repository named on the PC, with no key. Commits are still compared in the program's own repository, and a
bundle is still trusted only for its signature. Synthetic data only."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import release_bootstrap as releases
from app.core import smart_update as su, update_sign, updater
from tests.test_api import APICase

MIRROR = "pharmacy-owner/pharmacy-updates"


class TestUpdateRepoSetting(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-m063-")).resolve()
        self.file = self.tmp / "update_repo.txt"
        env = {k: v for k, v in os.environ.items() if k not in ("PHARM_UPDATE_REPO", "PHARM_UPDATE_REPO_FILE")}
        p = mock.patch.dict(os.environ, {**env, "PHARM_UPDATE_REPO_FILE": str(self.file)}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_default_is_the_programs_own_repository(self):
        self.assertEqual(updater.update_repo(), updater.DEFAULT_REPO)
        self.assertEqual(updater.code_repo(), updater.DEFAULT_REPO)

    def test_the_file_beside_the_key_names_the_bundle_repository(self):
        self.file.write_text(f" {MIRROR} \nanything else\n", encoding="utf-8")
        self.assertEqual(updater.update_repo(), MIRROR)
        self.assertEqual(updater.code_repo(), updater.DEFAULT_REPO)     # comparing commits stays on the code

    def test_a_file_written_by_windows_tools_is_read(self):
        # Notepad / PowerShell 5.1: UTF-8 with a byte-order mark, and UTF-16 (`echo name > file`)
        for data in (b"\xef\xbb\xbf" + MIRROR.encode() + b"\r\n", MIRROR.encode("utf-16") + "\r\n".encode("utf-16-le"),
                     ("\ufeff" + MIRROR + "\r\n").encode("utf-16-be")):
            with self.subTest(data=data[:4]):
                self.file.write_bytes(data)
                self.assertEqual(updater.update_repo(), MIRROR)

    def test_the_environment_wins_over_the_file(self):
        self.file.write_text("someone/else\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PHARM_UPDATE_REPO": MIRROR}):
            self.assertEqual(updater.update_repo(), MIRROR)

    def test_a_name_that_is_not_owner_slash_name_is_ignored(self):
        for bad in ("", "no-slash", "a/b/c", "../x/y", "https://github.com/a/b", "a/ b", "a/..", "-a/b"):
            with self.subTest(bad=bad):
                self.file.write_text(bad, encoding="utf-8")
                self.assertEqual(updater.update_repo(), updater.DEFAULT_REPO)
                with mock.patch.dict(os.environ, {"PHARM_UPDATE_REPO": bad}):
                    self.assertEqual(updater.update_repo(), updater.DEFAULT_REPO)

    def test_an_unreadable_file_falls_back(self):
        self.file.write_bytes(b"\xff\xfe\x00bad")
        self.assertEqual(updater.update_repo(), updater.DEFAULT_REPO)


@mock.patch.dict("os.environ", {"PHARM_TEST_OFFLINE_UPDATE": "0", "PHARM_UPDATE_REPO": MIRROR})
class TestButtonReadsTheBundleRepository(APICase):
    def test_bundle_from_the_mirror_commits_compared_in_the_code_repository(self):
        self.http_login()
        m = {"sha": "c" * 40, "channel": "main", "commit_time": 5, "python": su.python_tag(), "migrations": [],
             "notes": []}
        with mock.patch.object(updater, "installed", return_value={"sha": "a" * 40, "ref": "main"}), \
                mock.patch.object(updater, "read_token", return_value=None), \
                mock.patch.object(update_sign, "trusted_keys", return_value=[b"k" * 32]), \
                mock.patch.object(su, "bootstrap_level", return_value=releases.BOOTSTRAP), \
                mock.patch.object(su, "read_manifest", return_value=m) as manifest, \
                mock.patch.object(updater, "contains", return_value=True) as has:
            st = self.c.get("/api/system/update").json()
        source = manifest.call_args.args[0]
        self.assertEqual((source.repo, source.channel, source.token), (MIRROR, "main", None))
        has.assert_called_once_with(updater.DEFAULT_REPO, "a" * 40, "c" * 40, None)
        self.assertTrue(st["smart"]["enabled"] and st["smart"]["available"])


class TestCommandLineReadsTheBundleRepository(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-m063-cli-")).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("PHARM_")}
        p = mock.patch.dict(os.environ, {**env, "PHARM_DATA_DIR": str(self.tmp / "data"),
                                         "PHARM_UPDATE_REPO": MIRROR}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        import manage
        self.manage = manage

    def test_prepare_downloads_from_the_mirror(self):
        with mock.patch.object(updater, "read_token", return_value=None), \
                mock.patch.object(updater, "installed", return_value={"sha": "a" * 40, "ref": "main"}), \
                mock.patch.object(su, "prepare", return_value={"channel": "main"}) as prepare:
            self.manage.main(["update", "--prepare"])
        self.assertEqual((prepare.call_args.args[1].repo, prepare.call_args.args[1].channel), (MIRROR, "main"))

    def test_an_explicit_repo_still_wins(self):
        with mock.patch.object(updater, "read_token", return_value=None), \
                mock.patch.object(updater, "installed", return_value={"sha": "a" * 40, "ref": "main"}), \
                mock.patch.object(su, "prepare", return_value={"channel": "main"}) as prepare:
            self.manage.main(["update", "--prepare", "--repo", "x/y"])
        self.assertEqual(prepare.call_args.args[1].repo, "x/y")


class TestPrepareComparesInTheCodeRepository(unittest.TestCase):
    def test_a_github_source_on_the_mirror_compares_commits_in_the_code_repository(self):
        src = su.GitHubSource(MIRROR, "main", None)
        tmp = Path(tempfile.mkdtemp(prefix="pharm-m063-prep-"))
        with mock.patch.object(su, "bootstrap_level", return_value=releases.BOOTSTRAP), \
                mock.patch.object(releases, "current_root", return_value=tmp), \
                mock.patch.object(su, "_manifest_proof", return_value=None), \
                mock.patch.object(su, "_verify_proof", return_value={"sha": "c" * 40, "channel": "main"}), \
                mock.patch.object(update_sign, "trusted_keys", return_value=[b"k" * 32]), \
                mock.patch.object(updater, "installed", return_value={"sha": "a" * 40, "ref": "main"}), \
                mock.patch.object(su, "meets_version_floor", return_value=False) as floor:
            with self.assertRaisesRegex(updater.UpdateError, "أقدم"):
                su.prepare(mock.Mock(data_dir=tmp / "data"), src, legacy=tmp)
        self.assertEqual(floor.call_args.args[3], updater.DEFAULT_REPO)

    def test_a_folder_bundle_compares_nothing_online(self):
        tmp = Path(tempfile.mkdtemp(prefix="pharm-m063-folder-"))
        with mock.patch.object(su, "bootstrap_level", return_value=releases.BOOTSTRAP), \
                mock.patch.object(releases, "current_root", return_value=tmp), \
                mock.patch.object(su, "_manifest_proof", return_value=None), \
                mock.patch.object(su, "_verify_proof", return_value={"sha": "c" * 40, "channel": "main"}), \
                mock.patch.object(update_sign, "trusted_keys", return_value=[b"k" * 32]), \
                mock.patch.object(updater, "installed", return_value={"sha": "a" * 40, "ref": "main"}), \
                mock.patch.object(su, "meets_version_floor", return_value=False) as floor:
            with self.assertRaises(updater.UpdateError):
                su.prepare(mock.Mock(data_dir=tmp / "data"), su.FolderSource(tmp), legacy=tmp)
        self.assertIsNone(floor.call_args.args[3])


class TestInstallerCommitTime(unittest.TestCase):
    """Review on #778: a PC installed by the installer and never updated since had no commit time, so its first
    smart update compared two commits on GitHub, which a private repository answers only with a key."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-m063-ct-")).resolve()
        self.root, self.data = self.tmp / "program", self.tmp / "data"
        self.root.mkdir()
        self.data.mkdir()
        p = mock.patch.dict(os.environ, {"PHARM_INSTALL_ROOT": str(self.root)})
        p.start()
        self.addCleanup(p.stop)

    def build(self, **info):
        (self.root / "build_info.json").write_text(json.dumps(info), encoding="utf-8")

    def recorded(self, **info):
        (self.data / "installed_version.json").write_text(json.dumps(info), encoding="utf-8")

    def test_the_installed_build_carries_its_commit_time(self):
        self.build(sha="a" * 40, ref="main", commit_time=1765000000)
        self.recorded(sha="a" * 40, ref="main", source="installer")
        self.assertEqual(updater.installed(self.data)["commit_time"], 1765000000)

    def test_only_for_the_same_build_and_a_real_time(self):
        self.recorded(sha="a" * 40, ref="main", source="installer")
        for build in ({"sha": "b" * 40, "commit_time": 1765000000},           # another build than the one recorded
                      {"sha": "a" * 40, "commit_time": "1765000000"},         # not a number
                      {"sha": "a" * 40, "commit_time": True},
                      {"sha": "a" * 40, "commit_time": 0},
                      {"sha": "a" * 40}):
            with self.subTest(build=build):
                self.build(**build)
                self.assertNotIn("commit_time", updater.installed(self.data))
        (self.root / "build_info.json").write_text("{not json", encoding="utf-8")
        self.assertNotIn("commit_time", updater.installed(self.data))

    def test_a_recorded_time_is_kept(self):
        self.build(sha="a" * 40, commit_time=1765000000)
        self.recorded(sha="a" * 40, commit_time=1700000000)
        self.assertEqual(updater.installed(self.data)["commit_time"], 1700000000)

    def test_then_no_commit_comparison_is_asked(self):
        self.build(sha="a" * 40, ref="main", commit_time=1765000000)
        self.recorded(sha="a" * 40, ref="main", source="installer")
        info = updater.installed(self.data)
        with mock.patch.object(updater, "contains") as has:
            self.assertTrue(su.is_forward({"sha": "c" * 40, "commit_time": 1765000100}, info, updater.code_repo()))
            self.assertFalse(su.is_forward({"sha": "d" * 40, "commit_time": 1764000000}, info, updater.code_repo()))
        has.assert_not_called()

    def test_the_launcher_records_the_installers_commit_time(self):
        home = self.tmp / "code-releases"
        self.build(sha="a" * 40, ref="main", commit_time=1765000000)
        self.assertEqual(releases.adopt_installer(self.root, home),
                         {"sha": "a" * 40, "ref": "main", "commit_time": 1765000000})
        self.build(sha="b" * 40, ref="main", commit_time="soon")
        self.assertEqual(releases.adopt_installer(self.root, home), {"sha": "b" * 40, "ref": "main"})


if __name__ == "__main__":
    unittest.main()
