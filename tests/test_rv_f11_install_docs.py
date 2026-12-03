"""Review f11 (f-estock item 11): the install/release docs follow the real update path. A merge into main publishes
the signed bundle `update-main` (update-bundle.yml); windows-installer.yml runs only by hand and publishes the
review pre-release `installer-review`; `installer-latest` is the last installer and is never rebuilt (owner rule:
no new installer, everything comes from the update button)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = {n: (ROOT / "docs" / n).read_text(encoding="utf-8") for n in ("INSTALL.md", "GITHUB.md", "RELEASE_RUNBOOK.md")}


class InstallDocsFollowTheWorkflows(unittest.TestCase):
    def test_workflows_are_as_the_docs_say(self):
        wf = ROOT / ".github" / "workflows"
        installer = (wf / "windows-installer.yml").read_text(encoding="utf-8")
        self.assertEqual(installer.split("on:\n", 1)[1].split("permissions:", 1)[0].strip(), "workflow_dispatch:")
        self.assertIn("gh release create installer-review", installer)
        bundle = (wf / "update-bundle.yml").read_text(encoding="utf-8")
        self.assertIn("branches: [main, develop]", bundle)
        self.assertIn('tag="update-${{ github.ref_name }}"', bundle)

    def test_no_doc_says_a_push_to_main_publishes_installer_latest(self):
        for name, text in DOCS.items():
            current = text.split("الطريق الحالي", 1)[1].split("\n\n", 1)[0] if name == "RELEASE_RUNBOOK.md" else text
            for stale in ("على كل push لـ main", "بينشر `installer-latest`", "النشر من `main` بس",
                          "ساعتها نزّل ملف التثبيت الجديد"):
                self.assertNotIn(stale, current, name)

    def test_docs_name_the_real_path(self):
        self.assertIn("update-main", DOCS["INSTALL.md"])
        self.assertIn("installer-review", DOCS["INSTALL.md"])
        self.assertIn("update-main", DOCS["GITHUB.md"])
        self.assertIn("update-main", DOCS["RELEASE_RUNBOOK.md"].split("## 0.", 1)[0])   # the note before the old night


if __name__ == "__main__":
    unittest.main()
