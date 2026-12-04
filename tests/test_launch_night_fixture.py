"""The signed release the Windows launch-night e2e builds (tests/test_launch_night_e2e_windows.py) is judged
by the real launcher check on any OS: a correctly signed one is accepted, and everything the check exists to
refuse is still refused (no proof, a proof from a key the program does not trust, a changed file)."""
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import release_bootstrap as rb
from tests.test_launch_night_e2e_windows import ROOT, write_signed_release

RID = hashlib.sha256(b"launch-night-e2e").hexdigest()


class SignedReleaseFixture(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="ln-fixture-"))
        self.addCleanup(shutil.rmtree, self.t, ignore_errors=True)
        ignore = shutil.ignore_patterns("__pycache__", ".git", "node_modules", "_release", ".venv", "data")
        self.program = self.t / "program"
        shutil.copytree(ROOT, self.program, ignore=ignore)
        self.home = self.t / "data" / "code-releases"
        self.rel = self.home / "releases" / RID
        shutil.copytree(self.program, self.rel)

    def select(self, entry):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "active-release.json").write_text(json.dumps(
            {"protocol": 1, "legacy_root": str(self.program), "active": entry, "previous": None,
             "pending": False}), encoding="utf-8")

    def verify(self):
        return rb.verified_program(self.program, self.home)

    def test_a_correctly_signed_release_is_accepted(self):
        self.select(write_signed_release(self.program, self.rel, RID))
        self.assertEqual(self.verify(), self.rel)

    def test_the_publisher_keys_are_untouched(self):
        before = {p.name: p.read_bytes() for p in (ROOT / "release_keys").glob("*.pub")}
        write_signed_release(self.program, self.rel, RID)
        after = {p.name: p.read_bytes() for p in (self.program / "release_keys").glob("*.pub")}
        self.assertEqual({k: v for k, v in after.items() if k != "e2e-test.pub"}, before)
        self.assertEqual(sorted(set(after) - set(before)), ["e2e-test.pub"])
        self.assertEqual(sorted(p.name for p in (ROOT / "release_keys").glob("*.pub")), sorted(before))

    def test_a_release_without_the_startup_proof_is_still_refused(self):
        entry = write_signed_release(self.program, self.rel, RID)
        (self.rel / ".startup-proof.json").unlink()
        files = json.loads((self.rel / ".release-source.json").read_text(encoding="utf-8"))["files"]
        files.pop(".startup-proof.json")
        (self.rel / ".release-source.json").write_text(json.dumps({"id": RID, "files": files}), encoding="utf-8")
        self.select(entry)
        with self.assertRaises(rb.ReleaseError):
            self.verify()

    def test_the_old_fixture_shape_is_refused(self):
        files = {p.relative_to(self.rel).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.rel.rglob("*") if p.is_file()}
        (self.rel / ".release-source.json").write_text(json.dumps({"id": RID, "files": files}), encoding="utf-8")
        self.select({"id": RID, "sha": "e2e"})
        with self.assertRaises(rb.ReleaseError):
            self.verify()

    def test_a_proof_signed_by_an_untrusted_key_is_refused(self):
        self.select(write_signed_release(self.program, self.rel, RID, sign=False))
        with self.assertRaises(rb.ReleaseError):
            self.verify()

    def test_a_changed_file_is_refused(self):
        self.select(write_signed_release(self.program, self.rel, RID))
        with open(self.rel / "manage.py", "ab") as f:
            f.write(b"\n# changed after signing\n")
        with self.assertRaises(rb.ReleaseError):
            self.verify()

    def test_an_extra_file_is_refused(self):
        self.select(write_signed_release(self.program, self.rel, RID))
        (self.rel / "extra.py").write_text("x = 1\n", encoding="utf-8")
        with self.assertRaises(rb.ReleaseError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
