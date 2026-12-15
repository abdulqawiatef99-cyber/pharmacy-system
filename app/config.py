"""Runtime settings from environment variables (12-factor). Secrets such as the
AI API key are read from the environment only, never stored in the database
or committed to the repository."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    upload_dir: Path
    max_upload_bytes: int
    anthropic_api_key: str | None
    ai_model: str
    ai_timeout_s: int
    ai_key_path: Path
    cookie_secure: bool
    short_expiry_days: int
    total_tolerance_piasters: int
    backup_dir: Path | None = None
    allowed_hosts: tuple[str, ...] = ()        # extra Host names the owner allows (LAN name), #136

    @property
    def backup_path(self) -> Path:
        """Where the backups go, read on every use so a folder chosen on the backup screen applies at once:
        PHARM_BACKUP_DIR when set, else the folder chosen on the screen (backup_location.json in the data folder,
        owner 15/12: D:), else next to the data folder (installed: %LOCALAPPDATA%\\PharmacyPlatform\\backups)."""
        from .core import backup_location
        return backup_location.resolve(self.data_dir, self.backup_dir)


def default_data_dir() -> Path:
    """Without PHARM_DATA_DIR: the installed program's data folder on Windows (#80), so a maintenance command
    run from any folder reaches the real data instead of a new empty one; elsewhere ./data as before."""
    local = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local:
        return Path(local) / "PharmacyPlatform" / "data"
    return Path("data")


def read_ai_key(path: Path) -> str | None:
    """The AI (Anthropic) key saved on this machine. Owner 05/12: the key lives on the
    device only — never in the code, the repository or the database (so it is not in
    backups either). `manage.py set-ai-key` writes it; ANTHROPIC_API_KEY overrides it."""
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def save_ai_key(path: Path, key: str) -> None:
    """Write the key readable by this user only (best-effort chmod; Windows ACLs apply)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key.strip() + "\n", encoding="utf-8")
    for target, mode in ((path, 0o600), (path.parent, 0o700)):
        try:
            os.chmod(target, mode)
        except OSError:
            pass                    # Windows ACLs handle it; chmod is best-effort there


def load() -> Settings:
    data = (Path(os.environ["PHARM_DATA_DIR"]) if os.environ.get("PHARM_DATA_DIR") else default_data_dir()).resolve()
    key_path = Path(os.environ.get("PHARM_AI_KEY_PATH", data / "secrets" / "anthropic.key"))
    return Settings(
        data_dir=data,
        db_path=Path(os.environ.get("PHARM_DB_PATH", data / "pharmacy.db")),
        upload_dir=Path(os.environ.get("PHARM_UPLOAD_DIR", data / "uploads")),
        max_upload_bytes=int(os.environ.get("PHARM_MAX_UPLOAD_MB", "15")) * 1024 * 1024,
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY") or read_ai_key(key_path),
        ai_model=os.environ.get("PHARM_AI_MODEL", "claude-sonnet-5-5"),
        ai_timeout_s=int(os.environ.get("PHARM_AI_TIMEOUT", "90")),
        ai_key_path=key_path,
        cookie_secure=os.environ.get("PHARM_COOKIE_SECURE", "0") == "1",
        short_expiry_days=int(os.environ.get("PHARM_SHORT_EXPIRY_DAYS", "180")),
        total_tolerance_piasters=int(os.environ.get("PHARM_TOTAL_TOLERANCE", "100")),
        backup_dir=Path(os.environ["PHARM_BACKUP_DIR"]).resolve() if os.environ.get("PHARM_BACKUP_DIR") else None,
        allowed_hosts=tuple(h.strip() for h in os.environ.get("PHARM_ALLOWED_HOSTS", "").split(",") if h.strip()),
    )
