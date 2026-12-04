"""The program opens in its own window on the pharmacy PCs, never in a browser tab (owner 04/12/2026: «امنعه ع
الكومبيوتر»). The window is the browser's --app mode with its own profile, the same as the launcher's (U3-4).

- `only(data_dir)`: is the tab blocked on this PC (default yes; the owner can turn it off in data/app_window.json).
- `open_window(data_dir, url)`: start the window from the screen of a blocked tab. Never raises."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def only(data_dir: Path, *, launched: bool | None = None) -> bool:
    """Only a real install blocks tabs (the launcher sets PHARM_LAUNCHER=1); a test or developer server never does."""
    if launched is None:
        launched = os.environ.get("PHARM_LAUNCHER") == "1"
    if not launched:
        return False
    try:
        return bool(json.loads((Path(data_dir) / "app_window.json").read_text(encoding="utf-8")).get("only", True))
    except (OSError, ValueError, AttributeError):
        return True


def set_only(data_dir: Path, value: bool) -> None:
    (Path(data_dir) / "app_window.json").write_text(json.dumps({"only": bool(value)}), encoding="utf-8")


def browser(env=os.environ, exists=os.path.exists) -> str | None:
    """Edge (always on Windows 10/11) or Chrome, as the launcher picks it. None off Windows."""
    if os.name != "nt":
        return None
    roots = [env.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA") if env.get(k)]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for root in roots:
            exe = os.path.join(root, rel)
            if exists(exe):
                return exe
    return None


def command(exe: str, url: str, profile: Path) -> list[str]:
    return [exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate"]


def open_window(data_dir: Path, url: str, *, popen=subprocess.Popen, exe: str | None = None) -> dict:
    exe = exe or browser()
    if not exe:
        return {"ok": False, "reason": "no_browser"}
    profile = Path(data_dir).parent / "app-window"              # the launcher's own window profile
    try:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        popen(command(exe, url, profile), close_fds=True, creationflags=flags, cwd=str(Path(data_dir).parent))
        return {"ok": True}
    except OSError:
        return {"ok": False, "reason": "failed"}
