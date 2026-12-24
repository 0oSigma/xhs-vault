"""Standalone cookie persistence, multi-format cookie parsing, browser extraction, and incremental watermarks."""

from __future__ import annotations

import inspect
import json
import time
from pathlib import Path
from typing import Any

from .exceptions import SessionExpiredError

OWN_CONFIG_DIR = ".xhs-vault"
COMPAT_CONFIG_DIRS = (".xhs-boards", ".xhs-chat", ".xiaohongshu-cli")
COOKIE_FILENAME = "cookies.json"
WATERMARK_FILENAME = "watermark.json"

# Preferred order when auto-detecting installed browsers
BROWSER_PRIORITY = (
    "chrome",
    "arc",
    "edge",
    "brave",
    "chromium",
    "firefox",
    "safari",
    "opera",
    "opera_gx",
    "vivaldi",
    "librewolf",
)


def get_config_dir() -> Path:
    """Return (and create if missing) ~/.xhs-vault."""
    d = Path.home() / OWN_CONFIG_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_cookie_path() -> Path:
    """Return path to xhs-vault's own saved cookies file."""
    return get_config_dir() / COOKIE_FILENAME


def get_watermark_path() -> Path:
    """Return path to ~/.xhs-vault/watermark.json."""
    return get_config_dir() / WATERMARK_FILENAME


def _read_cookie_file(path: Path) -> dict[str, str] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("a1"):
            return {k: str(v) for k, v in raw.items() if k != "saved_at" and v is not None}
    except (OSError, json.JSONDecodeError):
        return None
    return None


def load_saved_cookies() -> dict[str, str] | None:
    """Load saved cookies from ~/.xhs-vault/cookies.json, falling back to ~/.xhs-boards, ~/.xhs-chat, ~/.xiaohongshu-cli."""
    own = _read_cookie_file(get_cookie_path())
    if own:
        return own
    for compat_dir in COMPAT_CONFIG_DIRS:
        compat = _read_cookie_file(Path.home() / compat_dir / COOKIE_FILENAME)
        if compat:
            return compat
    return None


def save_cookies(cookies: dict[str, str]) -> Path:
    """Persist cookies to ~/.xhs-vault/cookies.json with 0600 permissions."""
    path = get_cookie_path()
    payload: dict[str, Any] = {**cookies, "saved_at": time.time()}
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path


def clear_cookies() -> bool:
    """Delete ~/.xhs-vault/cookies.json if present."""
    path = get_cookie_path()
    if path.exists():
        path.unlink()
        return True
    return False


def cookies_to_string(cookies: dict[str, str]) -> str:
    """Serialize cookie dict into an HTTP Cookie header string."""
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k != "saved_at" and v)


def parse_cookie_input(raw_text: str) -> dict[str, str]:
    """
    Parse cookies from any of three common user-provided formats:
      1. Raw HTTP Cookie header string: ``a1=xxx; web_session=yyy; webId=zzz``
         (with optional leading ``Cookie:`` prefix or wrapping quotes)
      2. JSON dict: ``{"a1": "xxx", "web_session": "yyy"}``
      3. Browser extension JSON list (Cookie-Editor / EditThisCookie / Playwright):
         ``[{"name": "a1", "value": "xxx", "domain": ".xiaohongshu.com"}, ...]``
    """
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Cookie input is empty.")

    # Try JSON formats first
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
            cookies: dict[str, str] = {}
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if k != "saved_at" and v is not None and str(v).strip():
                        cookies[str(k).strip()] = str(v).strip()
            elif isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    domain = str(item.get("domain") or "")
                    if domain and "xiaohongshu.com" not in domain:
                        continue
                    name = str(item.get("name") or "").strip()
                    value = str(item.get("value") or "").strip()
                    if name and value:
                        cookies[name] = value
            if cookies.get("a1"):
                return cookies
            raise ValueError("JSON cookie input parsed, but no 'a1' cookie was found.")
        except json.JSONDecodeError:
            pass  # Fall through to header parser

    # Strip optional leading "Cookie:" header name and surrounding quotes
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()

    cookies = {}
    for part in text.replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if name and value:
            cookies[name] = value

    if not cookies.get("a1"):
        raise ValueError(
            "No 'a1' cookie found in input. Copy the full Cookie header from DevTools "
            "(Network -> any edith.xiaohongshu.com request -> Request Headers -> cookie) "
            "or export JSON from Cookie-Editor."
        )
    return cookies


def load_watermark(user_id: str) -> dict[str, Any]:
    """Load incremental watermark for a given user_id (falls back to legacy ~/.xhs-boards/watermark.json)."""
    candidates = [get_watermark_path(), Path.home() / ".xhs-boards" / WATERMARK_FILENAME]
    for path in candidates:
        if not path.exists():
            continue
        try:
            all_wm = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(all_wm, dict) and isinstance(all_wm.get(user_id), dict):
                return dict(all_wm[user_id])
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def save_watermark(user_id: str, updates: dict[str, Any]) -> Path:
    """Merge and persist incremental watermark fields for a given user_id."""
    path = get_watermark_path()
    all_wm: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                all_wm = loaded
        except (OSError, json.JSONDecodeError):
            all_wm = {}
    entry = dict(all_wm.get(user_id) or {})
    entry.update(updates)
    entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    all_wm[user_id] = entry
    path.write_text(json.dumps(all_wm, indent=2, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path


def save_chat_watermark(user_id: str, chat_key: str, last_store_id: int) -> Path:
    """Persist monotonic per-chat store_id watermark inside ~/.xhs-vault/watermark.json."""
    cur = load_watermark(user_id)
    chat_map = dict(cur.get("chat_store_ids") or {})
    prev = int(chat_map.get(chat_key) or 0)
    chat_map[chat_key] = max(prev, int(last_store_id))
    return save_watermark(user_id, {"chat_store_ids": chat_map})


def available_browsers() -> tuple[str, ...]:
    """Return browser loader names supported by browser_cookie3."""
    import browser_cookie3 as bc3

    names = [
        name
        for name in dir(bc3)
        if not name.startswith("_")
        and name != "load"
        and callable(getattr(bc3, name))
        and hasattr(getattr(bc3, name), "__code__")
        and "domain_name" in inspect.signature(getattr(bc3, name)).parameters
    ]
    ordered = [b for b in BROWSER_PRIORITY if b in names]
    ordered.extend(sorted(b for b in names if b not in ordered))
    return tuple(ordered)


def extract_browser_cookies(source: str = "auto") -> tuple[str, dict[str, str]]:
    """Extract Xiaohongshu cookies from a local browser and save them."""
    import browser_cookie3 as bc3

    source = (source or "auto").strip().lower()
    supported = available_browsers()
    candidates = supported if source == "auto" else (source,)
    if source != "auto" and source not in supported:
        raise ValueError(f"Unsupported browser {source!r}. Supported: {', '.join(supported)}")

    last_err = ""
    for browser in candidates:
        loader = getattr(bc3, browser, None)
        if not callable(loader):
            continue
        try:
            jar = loader(domain_name=".xiaohongshu.com")
            cookies = {
                c.name: c.value
                for c in jar
                if c.name and c.value and "xiaohongshu.com" in (c.domain or "")
            }
            if cookies.get("a1"):
                save_cookies(cookies)
                return browser, cookies
        except Exception as exc:
            last_err = f"{browser}: {exc}"
            continue

    detail = f" (last error: {last_err})" if last_err else ""
    raise SessionExpiredError(
        f"No 'a1' cookie found for xiaohongshu.com in {source}{detail}. "
        "Either log in at https://www.xiaohongshu.com/ in Chrome and run "
        "`xhs-vault login --cookie-source chrome`, or paste your Cookie header safely via "
        "`pbpaste | xhs-vault login --from-stdin` (works for Safari / Windows / remote hosts)."
    )
