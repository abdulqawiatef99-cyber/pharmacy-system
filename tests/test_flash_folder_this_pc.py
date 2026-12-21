"""SA-04 (security review 15/12/2026): the flash-drive backup folder is changed from this PC's own screen only.

Every hourly backup (password and PIN hashes inside) goes to that folder, so a session on another PC of the
network may not point it somewhere else. The screen always sends the folder with the other settings: the same
folder sent back from another PC still saves the rest."""
from starlette.testclient import TestClient

from tests.test_backup_restore_screen import H, OWNER_PW, _RestoreCase


class TestFlashFolderThisPc(_RestoreCase):
    def lan_client(self):
        async def from_another_pc(scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=("192.168.1.50", 51515))
            await self.app(scope, receive, send)
        c = TestClient(from_another_pc, base_url="http://127.0.0.1:8000")
        r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def test_flash_folder_changed_from_another_pc(self):
        c = self.lan_client()
        r = c.put("/api/backup", headers=H, json={"offsite_dir": str(self.tmp / "public-share")})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["code"], "flash_dir_local_only")
        self.assertEqual(c.get("/api/backup", headers=H).json().get("offsite_dir") or "", "")

    def test_this_pc_changes_it(self):
        c = TestClient(self.app)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        (self.tmp / "flash").mkdir()
        r = c.put("/api/backup", headers=H, json={"offsite_dir": str(self.tmp / "flash")})
        self.assertEqual(r.status_code, 200, r.text)

    def test_other_settings_still_save_from_another_pc(self):
        c = self.lan_client()
        r = c.put("/api/backup", headers=H, json={"offsite_dir": "", "keep_last": 7})
        self.assertEqual(r.status_code, 200, r.text)
