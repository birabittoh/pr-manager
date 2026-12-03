"""Runtime settings stored in the database and editable from the UI.

Covers the MLOL credentials (several, tried in order), the Telegram settings and
THRESHOLD_DATE / SCHEDULER_TIME / MIN_SCALE. Everything else stays in .env
(see modules.config). On first start the values found in the environment are
copied into the database (seed_from_env); from then on the database wins.
"""
import logging
import re
from contextlib import contextmanager
from datetime import datetime
from threading import Lock

from modules import config
from modules.database import db, Setting, MlolCredential

logger = logging.getLogger(__name__)


class SettingsError(ValueError):
    """Raised when a submitted value is invalid."""


def _int(v: str) -> int:
    try:
        return int(str(v).strip())
    except ValueError:
        raise SettingsError("must be an integer")


def _v_api_id(v: str) -> str:
    return str(_int(v))


def _v_min_scale(v: str) -> str:
    n = _int(v)
    if n < 1:
        raise SettingsError("must be a positive integer")
    return str(n)


def _v_threshold(v: str) -> str:
    v = str(v).strip()
    try:
        datetime.strptime(v, "%Y%m%d")
    except ValueError:
        raise SettingsError("must be a valid date in YYYYMMDD format")
    return v


def _v_time(v: str) -> str:
    v = str(v).strip()
    if not re.fullmatch(r"\d{1,2}:\d{2}", v):
        raise SettingsError("must be HH:MM")
    h, m = map(int, v.split(":"))
    if h > 23 or m > 59:
        raise SettingsError("must be HH:MM")
    return f"{h:02d}:{m:02d}"


def _v_str(v: str) -> str:
    return str(v).strip()


SPECS: dict[str, dict] = {
    "TELEGRAM_API_ID": {"validate": _v_api_id, "secret": False, "required": False},
    "TELEGRAM_API_HASH": {"validate": _v_str, "secret": True, "required": False},
    "TELEGRAM_CHANNEL": {"validate": _v_str, "secret": False, "required": False},
    "TELEGRAM_CHAT_ID": {"validate": _v_str, "secret": False, "required": False},
    "TELEGRAM_BOT_TOKEN": {"validate": _v_str, "secret": True, "required": False},
    "THRESHOLD_DATE": {"validate": _v_threshold, "secret": False, "required": True},
    "SCHEDULER_TIME": {"validate": _v_time, "secret": False, "required": True},
    "MIN_SCALE": {"validate": _v_min_scale, "secret": False, "required": True},
}

_lock = Lock()
_cache: dict[str, str | None] | None = None


@contextmanager
def _conn():
    """Open the (thread-local) connection only if the caller hasn't, and close only what we opened."""
    was_closed = db.is_closed()
    if was_closed:
        db.connect()
    try:
        yield
    finally:
        if was_closed and not db.is_closed():
            db.close()


def _env_fallback(key: str) -> str | None:
    val = getattr(config, key, None)
    return None if val is None else str(val)


def _load() -> dict[str, str | None]:
    global _cache
    with _lock:
        if _cache is None:
            try:
                with _conn():
                    _cache = {s.key: s.value for s in Setting.select()}
            except Exception as e:  # table not created yet (e.g. helper scripts): use .env
                logger.debug("Settings table unavailable, using .env values: %s", e)
                return {}
        return _cache


def _invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def get_str(key: str) -> str | None:
    """Stored value, falling back to .env when nothing is stored for the key yet."""
    if key not in SPECS:
        raise KeyError(key)
    stored = _load()
    if key in stored:
        return stored[key] or None
    return _env_fallback(key)


def get_int(key: str) -> int | None:
    v = get_str(key)
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def threshold_date() -> str:
    return get_str("THRESHOLD_DATE") or config.THRESHOLD_DATE


def scheduler_time() -> str:
    return get_str("SCHEDULER_TIME") or config.SCHEDULER_TIME


def min_scale() -> int:
    return get_int("MIN_SCALE") or config.MIN_SCALE


def telegram_api_id() -> int | None:
    return get_int("TELEGRAM_API_ID")


def telegram_api_hash() -> str | None:
    return get_str("TELEGRAM_API_HASH")


def telegram_channel() -> str | None:
    return get_str("TELEGRAM_CHANNEL")


def telegram_chat_id() -> str | None:
    return get_str("TELEGRAM_CHAT_ID")


def telegram_bot_token() -> str | None:
    return get_str("TELEGRAM_BOT_TOKEN")


def snapshot() -> dict:
    """Current settings for the UI: secrets are never returned, only whether they are set."""
    values: dict[str, str | None] = {}
    secrets_set: dict[str, bool] = {}
    for key, spec in SPECS.items():
        v = get_str(key)
        if spec["secret"]:
            secrets_set[key] = bool(v)
        else:
            values[key] = v
    return {"values": values, "secrets": secrets_set}


def update(values: dict[str, str | None], clear: list[str] | None = None) -> None:
    """Validate everything first, then write. Blank secrets stay unchanged unless listed in `clear`."""
    clear = clear or []
    errors: dict[str, str] = {}
    to_write: dict[str, str | None] = {}

    for key, raw in values.items():
        spec = SPECS.get(key)
        if spec is None:
            errors[key] = "unknown setting"
            continue
        raw = "" if raw is None else str(raw).strip()
        if raw == "":
            if spec["secret"]:
                continue  # blank secret = keep current
            if spec["required"]:
                errors[key] = "is required"
                continue
            to_write[key] = None
            continue
        try:
            to_write[key] = spec["validate"](raw)
        except SettingsError as e:
            errors[key] = str(e)

    for key in clear:
        spec = SPECS.get(key)
        if spec is None or spec["required"]:
            errors[key] = "cannot be cleared"
        else:
            to_write[key] = None

    if errors:
        raise SettingsError("; ".join(f"{k}: {m}" for k, m in errors.items()))

    with _conn():
        with db.atomic():
            for key, val in to_write.items():
                Setting.replace(key=key, value=val, updated_at=datetime.now()).execute()
    _invalidate()


# ---------------------------------------------------------------- MLOL credentials

def _validate_website(v: str) -> str:
    v = (v or "").strip().rstrip("/")
    if not re.fullmatch(r"https?://[^\s/]+(/\S*)?", v):
        raise SettingsError("website must be an http(s) URL")
    return v


def list_mlol_credentials() -> list[MlolCredential]:
    with _conn():
        return list(MlolCredential.select().order_by(MlolCredential.position, MlolCredential.id))


def active_mlol_credentials() -> list[MlolCredential]:
    return [c for c in list_mlol_credentials() if not c.invalid]


def add_mlol_credential(website: str, username: str, password: str) -> MlolCredential:
    website = _validate_website(website)
    username = (username or "").strip()
    if not username or not password:
        raise SettingsError("username and password are required")
    with _conn():
        last = MlolCredential.select().order_by(MlolCredential.position.desc()).first()
        pos = (last.position + 1) if last else 0
        return MlolCredential.create(website=website, username=username, password=password, position=pos)


def update_mlol_credential(cred_id: int, website: str | None = None, username: str | None = None,
                           password: str | None = None, invalid: bool | None = None) -> bool:
    """Edit a credential. Editing the login data (or invalid=False) makes it usable again."""
    with _conn():
        cred = MlolCredential.get_or_none(MlolCredential.id == cred_id)
        if cred is None:
            return False
        changed_login = False
        if website:
            cred.website = _validate_website(website)
            changed_login = True
        if username and username.strip():
            cred.username = username.strip()
            changed_login = True
        if password:  # blank = keep
            cred.password = password
            changed_login = True
        if invalid is True:
            cred.invalid = True
            cred.invalid_reason = "Disabled manually"
            cred.invalidated_at = datetime.now()
        elif invalid is False or changed_login:
            cred.invalid = False
            cred.invalid_reason = None
            cred.invalidated_at = None
        cred.save()
        return True


def delete_mlol_credential(cred_id: int) -> bool:
    with _conn():
        return MlolCredential.delete().where(MlolCredential.id == cred_id).execute() > 0


def move_mlol_credential(cred_id: int, direction: str) -> bool:
    if direction not in ("up", "down"):
        raise SettingsError("direction must be 'up' or 'down'")
    with _conn(), db.atomic():
        creds = list(MlolCredential.select().order_by(MlolCredential.position, MlolCredential.id))
        idx = next((i for i, c in enumerate(creds) if c.id == cred_id), None)
        if idx is None:
            return False
        other = idx - 1 if direction == "up" else idx + 1
        if 0 <= other < len(creds):
            creds[idx], creds[other] = creds[other], creds[idx]
        for pos, c in enumerate(creds):  # renumber so ties never linger
            if c.position != pos:
                MlolCredential.update(position=pos).where(MlolCredential.id == c.id).execute()
        return True


def mark_mlol_invalid(cred_id: int, reason: str) -> None:
    with _conn():
        MlolCredential.update(
            invalid=True, invalid_reason=reason[:250], invalidated_at=datetime.now()
        ).where(MlolCredential.id == cred_id).execute()


def mark_mlol_success(cred_id: int) -> None:
    with _conn():
        MlolCredential.update(last_success_at=datetime.now()).where(MlolCredential.id == cred_id).execute()


# ---------------------------------------------------------------- seeding

def seed_from_env() -> None:
    """One-time import of the values currently in .env, so upgrading needs no manual step."""
    with _conn():
        existing = {s.key for s in Setting.select()}
        for key in SPECS:
            if key in existing:
                continue
            val = _env_fallback(key)
            if val:
                Setting.create(key=key, value=val)
                logger.info("Imported %s from the environment into the database", key)
        if MlolCredential.select().count() == 0 and config.MLOL_USERNAME and config.MLOL_PASSWORD:
            MlolCredential.create(
                website=config.MLOL_WEBSITE, username=config.MLOL_USERNAME,
                password=config.MLOL_PASSWORD, position=0,
            )
            logger.info("Imported the MLOL credential from the environment into the database")
    _invalidate()
