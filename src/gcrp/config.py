from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from dotenv import dotenv_values


TOKEN_KEYS = ("GAIA_TOKEN", "GAIA_AIP_TOKEN", "AIP_TOKEN")
KEYRING_SERVICE = "GCRP Gaia@AIP"
KEYRING_ACCOUNT = "gaia.aip.de"
PRIMARY_ACCOUNT = "primary"


def normalize_token(value: str) -> str:
    value = value.strip()
    if value[:6].lower() == "token ":
        value = value[6:].strip()
    if not value or not value.isascii() or any(not 33 <= ord(c) <= 126 for c in value):
        raise ValueError("Invalid Gaia token")
    return value


def save_token(value: str) -> None:
    import keyring

    keyring.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, normalize_token(value))


def delete_token() -> None:
    import keyring

    if keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT) is not None:
        keyring.delete_password(KEYRING_SERVICE, KEYRING_ACCOUNT)


def legacy_account_token(account_ref: str) -> str | None:
    """Read the credential used to submit an existing TAP job in an older release."""
    import keyring

    return keyring.get_password(KEYRING_SERVICE, f"{KEYRING_ACCOUNT}/account/{account_ref}")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    token: str = field(default="", repr=False)
    tap_url: str = "https://gaia.aip.de/tap"
    delivery_url: str = "https://gaia.aip.de/uws/data-delivery"
    connect_timeout: float = 30.0
    read_timeout: float = 120.0
    poll_interval: float = 5.0
    job_timeout: float = 7200.0
    shard_rows: int = 50000
    delivery_batch: int = 1000
    tap_id_batch: int = 50000
    delivery_transfer_batch: int = 100
    cache_namespace: str = ""
    terminal_query_retries: int = 2
    direct_tap_tables: tuple[str,...] = ()
    credential_source: str = "anonymous"
    keyring_unavailable: bool = False
    position_page_rows: int | None = None
    tap_parallel_tables: int = 1
    tap_verified_batches: bool = True

    @property
    def access_mode(self) -> str:
        return "token" if self.token else "anonymous"

    @property
    def masked_mode(self) -> str:
        if not self.token:
            return self.access_mode
        prefix = self.token[:min(4, len(self.token) // 2)]
        return f"token: {prefix}… ({len(self.token)} симв.)"

    @classmethod
    def load(cls, root: Path | None = None) -> "Settings":
        root = (root or Path(__file__).resolve().parents[2]).resolve()
        config_file = os.getenv("GCRP_ENV_FILE")
        dotenv = dotenv_values(Path(config_file) if config_file else root / ".env")

        def setting(key, default=None):
            return os.environ.get(key, dotenv.get(key, default)) or default

        token = ""
        source = "anonymous"
        keyring_unavailable = setting("GCRP_NO_KEYRING") == "1"
        for key in TOKEN_KEYS:
            value = setting(key, "")
            if value.strip():
                token = normalize_token(value)
                source = "environment" if key in os.environ else "dotenv"
                break
        if not token and not keyring_unavailable:
            try:
                import keyring
                stored = keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
                if stored:
                    token = normalize_token(stored)
                    source = "keyring"
            except Exception:
                keyring_unavailable = True
        data = Path(setting("GCRP_DATA_DIR", str(root / "data")))
        if not data.is_absolute():
            data = root / data
        position_page_rows = setting("GCRP_POSITION_PAGE_ROWS")
        from .download_preferences import load_parallel_download

        tap_parallel_tables = int(setting("GCRP_TAP_PARALLEL_TABLES", "2" if load_parallel_download(data) else "1"))
        if tap_parallel_tables not in (1, 2):
            raise ValueError("GCRP_TAP_PARALLEL_TABLES must be 1 or 2")
        return cls(data_dir=data.resolve(), token=token, credential_source=source,
                   keyring_unavailable=keyring_unavailable,
                   position_page_rows=int(position_page_rows) if position_page_rows is not None else None,
                   tap_parallel_tables=tap_parallel_tables)

