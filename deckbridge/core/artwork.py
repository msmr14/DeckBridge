"""Artwork downloader with connection pooling, pre-hop SSRF validation, and Pillow normalization."""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import socket
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from requests.exceptions import ConnectionError, RequestException, SSLError, Timeout

from deckbridge.core.models import CoverVariant
from deckbridge.core.vdf_store import is_safe_grid_path
from deckbridge.version import USER_AGENT

logger = logging.getLogger("DeckBridge.Artwork")

# Protect against Pillow decompression bombs while allowing legitimate 4K artwork
Image.MAX_IMAGE_PIXELS = 40_000_000

MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB per artwork asset
MAX_JSON_BYTES = 2 * 1024 * 1024  # 2 MB for JSON API responses
MAX_REDIRECT_HOPS = 5

# Optional API key via environment variable (no hardcoded secret in source code)
SGDB_ENV_VAR = "DECKBRIDGE_SGDB_KEY"

DLC_SOUNDTRACK_KEYWORDS: tuple[str, ...] = (
    "soundtrack",
    "ost",
    "songs of the",
    "баллады",
    "песни",
    "музыка",
    "score",
    "artbook",
    "артбук",
    "wallpaper",
    "guide",
    "manual",
    "dlc",
    "дополнение",
    "season pass",
    "expansion pack",
    "skin",
    "облик",
    "скин",
    "outfit",
    "костюм",
    "gadget",
    "upgrade",
    "bonus content",
    "demo",
    "playtest",
    "server",
    "pack",
    "набор",
)

VALVE_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "store.steampowered.com",
        "shared.steamstatic.com",
        "shared.cloudflare.steamstatic.com",
        "shared.fastly.steamstatic.com",
        "steamcdn-a.akamaihd.net",
        "cdn.cloudflare.steamstatic.com",
        "cdn.akamai.steamstatic.com",
    }
)

STEAMGRIDDB_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "steamgriddb.com",
        "www.steamgriddb.com",
        "cdn2.steamgriddb.com",
        "images.steamgriddb.com",
    }
)

ARTWORK_ALLOWED_DOMAINS: frozenset[str] = VALVE_ALLOWED_DOMAINS | STEAMGRIDDB_ALLOWED_DOMAINS

_SESSION_LOCK = threading.Lock()
_SHARED_SESSION: requests.Session | None = None

_CACHE_LOCK = threading.Lock()
_STORE_APPID_CACHE: OrderedDict[str, int | None] = OrderedDict()
_MAX_CACHE_ENTRIES = 512

_RATE_LOCK = threading.Lock()
_LAST_STORE_REQ_TIME = 0.0
_STORE_MIN_INTERVAL = 0.20


def _get_session() -> requests.Session:
    global _SHARED_SESSION
    with _SESSION_LOCK:
        if _SHARED_SESSION is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16)
            session.mount("https://", adapter)
            session.headers.update({"User-Agent": USER_AGENT})
            _SHARED_SESSION = session
        return _SHARED_SESSION


def resolve_sgdb_key(explicit_key: str | None = None) -> str:
    """Resolves SteamGridDB API key from explicit config or DECKBRIDGE_SGDB_KEY env var."""
    if explicit_key and str(explicit_key).strip():
        return str(explicit_key).strip()
    return os.environ.get(SGDB_ENV_VAR, "").strip()


def is_safe_valve_url(url: str) -> bool:
    """Validates HTTPS URL against official Valve domains with SSRF hardening."""
    return _is_safe_url_for_domains(url, VALVE_ALLOWED_DOMAINS)


def is_safe_artwork_url(url: str) -> bool:
    """Validates HTTPS URL against Valve and SteamGridDB CDN domains."""
    return _is_safe_url_for_domains(url, ARTWORK_ALLOWED_DOMAINS)


def _is_safe_url_for_domains(url: str, allowed_domains: frozenset[str]) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme.lower() != "https":
            return False
        if parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 443):
            return False
        hostname = (parsed.hostname or "").lower()
        return hostname in allowed_domains
    except Exception:
        return False


def safe_requests_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float | tuple[float, float] = (3.0, 6.0),
    max_retries: int = 2,
    max_bytes: int = MAX_IMAGE_BYTES,
    cancel_event: threading.Event | None = None,
) -> requests.Response | None:
    """
    Executes an HTTPS GET with:
    - Pre-request and pre-hop redirect SSRF validation (never connects to untrusted hosts).
    - Bounded response streaming (`max_bytes`) to prevent memory exhaustion.
    - Connection pooling via shared requests.Session.
    - Backoff on HTTP 429 and transient socket errors.
    """
    if not is_safe_artwork_url(url):
        logger.warning("Blocked non-allowlisted URL before request: %s", url)
        return None

    session = _get_session()
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)

    for attempt in range(max_retries + 1):
        if cancel_event and cancel_event.is_set():
            return None

        current_url = url.strip()
        try:
            for _hop in range(MAX_REDIRECT_HOPS + 1):
                if cancel_event and cancel_event.is_set():
                    return None
                if not is_safe_artwork_url(current_url):
                    logger.warning("Blocked unsafe redirect target before hop: %s", current_url)
                    return None

                resp = session.get(
                    current_url,
                    headers=req_headers,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                )

                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location", "")
                    resp.close()
                    if not location:
                        return None
                    current_url = urljoin(current_url, location)
                    continue

                if resp.status_code == 429:
                    resp.close()
                    wait_sec = min(4.0, 0.8 * (2**attempt))
                    logger.warning("HTTP 429 rate limit for %s; backing off %.1fs", current_url, wait_sec)
                    if cancel_event:
                        cancel_event.wait(wait_sec)
                    else:
                        time.sleep(wait_sec)
                    break

                # Enforce bounded body read
                chunks: list[bytes] = []
                total = 0
                try:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if cancel_event and cancel_event.is_set():
                            resp.close()
                            return None
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            logger.warning(
                                "Response exceeded max size (%d bytes) for %s",
                                max_bytes,
                                current_url,
                            )
                            resp.close()
                            return None
                        chunks.append(chunk)
                finally:
                    resp.close()

                resp._content = b"".join(chunks)
                resp._content_consumed = True  # type: ignore[attr-defined]
                return resp
            else:
                logger.warning("Too many redirects (>%d) for %s", MAX_REDIRECT_HOPS, url)
                return None

        except (Timeout, TimeoutError) as exc:
            logger.debug("Timeout fetching %s (attempt %d): %s", url, attempt + 1, exc)
        except (ConnectionError, socket.gaierror, ConnectionResetError, ConnectionRefusedError) as exc:
            logger.debug("Connection error fetching %s (attempt %d): %s", url, attempt + 1, exc)
        except SSLError as exc:
            logger.debug("SSL error fetching %s: %s", url, exc)
            return None
        except (RequestException, OSError) as exc:
            logger.debug("Request error fetching %s: %s", url, exc)

        if attempt < max_retries:
            if cancel_event:
                cancel_event.wait(0.35)
            else:
                time.sleep(0.35)

    return None


def _paced_store_get(
    url: str,
    timeout: tuple[float, float] = (3.0, 5.0),
    cancel_event: threading.Event | None = None,
) -> requests.Response | None:
    """Rate-limited GET for Valve Storefront API to prevent HTTP 429 throttling."""
    global _LAST_STORE_REQ_TIME
    with _RATE_LOCK:
        now = time.monotonic()
        wait = _STORE_MIN_INTERVAL - (now - _LAST_STORE_REQ_TIME)
        if wait > 0:
            time.sleep(wait)
        _LAST_STORE_REQ_TIME = time.monotonic()
    return safe_requests_get(
        url,
        timeout=timeout,
        max_retries=2,
        max_bytes=MAX_JSON_BYTES,
        cancel_event=cancel_event,
    )


class SteamGridDBClient:
    """Client for SteamGridDB API v2 (https://www.steamgriddb.com/api/v2)."""

    BASE_URL = "https://www.steamgriddb.com/api/v2"

    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = resolve_sgdb_key(api_key)

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": USER_AGENT,
        }

    def search_game(
        self,
        term: str,
        cancel_event: threading.Event | None = None,
    ) -> int | None:
        if not self.api_key or not term or not term.strip():
            return None
        url = f"{self.BASE_URL}/search/autocomplete/{quote(term.strip())}"
        resp = safe_requests_get(
            url,
            headers=self._headers(),
            timeout=(3.0, 5.0),
            max_retries=1,
            max_bytes=MAX_JSON_BYTES,
            cancel_event=cancel_event,
        )
        if not resp or resp.status_code != 200:
            return None
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("success") and data.get("data"):
                first = data["data"][0]
                if isinstance(first, dict) and first.get("id"):
                    return int(first["id"])
        except Exception as exc:
            logger.debug("SteamGridDB search parse error for '%s': %s", term, exc)
        return None

    def get_game_by_steam_appid(
        self,
        steam_appid: int,
        cancel_event: threading.Event | None = None,
    ) -> int | None:
        if not self.api_key or steam_appid <= 0:
            return None
        url = f"{self.BASE_URL}/games/steam/{steam_appid}"
        resp = safe_requests_get(
            url,
            headers=self._headers(),
            timeout=(3.0, 5.0),
            max_retries=1,
            max_bytes=MAX_JSON_BYTES,
            cancel_event=cancel_event,
        )
        if not resp or resp.status_code != 200:
            return None
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("success") and isinstance(data.get("data"), dict):
                gid = data["data"].get("id")
                if gid:
                    return int(gid)
        except Exception as exc:
            logger.debug("SteamGridDB steam lookup failed for %s: %s", steam_appid, exc)
        return None

    def get_artwork_urls(
        self,
        game_id: int,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, str]:
        urls: dict[str, str] = {}
        if not self.api_key or game_id <= 0:
            return urls

        endpoints = (
            ("poster", f"{self.BASE_URL}/grids/game/{game_id}?dimensions=600x900"),
            ("capsule", f"{self.BASE_URL}/grids/game/{game_id}?dimensions=920x430,460x215"),
            ("hero", f"{self.BASE_URL}/heroes/game/{game_id}"),
            ("logo", f"{self.BASE_URL}/logos/game/{game_id}"),
            ("icon", f"{self.BASE_URL}/icons/game/{game_id}"),
        )
        for key, endpoint in endpoints:
            if cancel_event and cancel_event.is_set():
                break
            resp = safe_requests_get(
                endpoint,
                headers=self._headers(),
                timeout=(3.0, 5.0),
                max_retries=1,
                max_bytes=MAX_JSON_BYTES,
                cancel_event=cancel_event,
            )
            if not resp or resp.status_code != 200:
                continue
            try:
                data = resp.json()
                items = data.get("data") if isinstance(data, dict) and data.get("success") else None
                if isinstance(items, list) and items and isinstance(items[0], dict):
                    art_url = items[0].get("url")
                    if isinstance(art_url, str) and is_safe_artwork_url(art_url):
                        urls[key] = art_url
            except Exception as exc:
                logger.debug("SteamGridDB %s fetch error: %s", key, exc)

        return urls

    def get_poster_candidates(
        self,
        clean_name: str,
        limit: int = 4,
        cancel_event: threading.Event | None = None,
    ) -> list[dict[str, str]]:
        if not self.api_key:
            return []
        gid = self.search_game(clean_name, cancel_event=cancel_event)
        if not gid:
            return []
        url = f"{self.BASE_URL}/grids/game/{gid}?dimensions=600x900"
        resp = safe_requests_get(
            url,
            headers=self._headers(),
            timeout=(3.0, 5.0),
            max_retries=1,
            max_bytes=MAX_JSON_BYTES,
            cancel_event=cancel_event,
        )
        if not resp or resp.status_code != 200:
            return []
        out: list[dict[str, str]] = []
        try:
            data = resp.json()
            grids = data.get("data", []) if isinstance(data, dict) else []
            for item in grids[:limit]:
                if not isinstance(item, dict):
                    continue
                g_url = str(item.get("url") or "")
                thumb = str(item.get("thumb") or g_url)
                if is_safe_artwork_url(g_url):
                    out.append(
                        {
                            "url": g_url,
                            "thumb": thumb if is_safe_artwork_url(thumb) else g_url,
                        }
                    )
        except Exception as exc:
            logger.debug("SteamGridDB poster candidates parse error: %s", exc)
        return out


def _normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9\u0400-\u04FF]", "", text).lower()


def _cache_get(key: str) -> tuple[bool, int | None]:
    with _CACHE_LOCK:
        if key in _STORE_APPID_CACHE:
            _STORE_APPID_CACHE.move_to_end(key)
            return True, _STORE_APPID_CACHE[key]
        return False, None


def _cache_set(key: str, value: int | None) -> None:
    with _CACHE_LOCK:
        _STORE_APPID_CACHE[key] = value
        _STORE_APPID_CACHE.move_to_end(key)
        while len(_STORE_APPID_CACHE) > _MAX_CACHE_ENTRIES:
            _STORE_APPID_CACHE.popitem(last=False)


def clear_store_appid_cache() -> None:
    """Clears the in-memory Steam Store AppID cache."""
    with _CACHE_LOCK:
        _STORE_APPID_CACHE.clear()


def search_steam_store_appid(
    clean_name: str,
    cancel_event: threading.Event | None = None,
) -> int | None:
    """
    Searches Valve's public Storefront API for the official Steam AppID.
    Uses a minimal number of requests (English/US first, fallback only on miss)
    and filters out DLCs, soundtracks, and skin packs.
    """
    if not clean_name or not isinstance(clean_name, str) or not clean_name.strip():
        return None

    clean_name = clean_name.strip()
    cache_key = clean_name.lower()
    hit, cached_val = _cache_get(cache_key)
    if hit:
        return cached_val

    terms_to_try: list[str] = [clean_name]

    without_edition = re.sub(
        r"\b(ultimate|royal|deluxe|gold|goty|game of the year|enhanced|definitive|"
        r"special|collector'?s?|complete|digital deluxe)\s*(?:edition|cut|pack)?\b",
        "",
        clean_name,
        flags=re.IGNORECASE,
    ).strip(" -:")
    if without_edition and without_edition.lower() != clean_name.lower():
        terms_to_try.append(without_edition)

    for sep in (":", " - "):
        if sep in clean_name:
            main_part = clean_name.split(sep, 1)[0].strip()
            if main_part and main_part not in terms_to_try:
                terms_to_try.append(main_part)

    # Check if title contains Cyrillic to prioritize RU locale only when relevant
    has_cyrillic = bool(re.search(r"[\u0400-\u04FF]", clean_name))
    locale_pairs = (
        [("russian", "RU"), ("english", "US")]
        if has_cyrillic
        else [("english", "US"), ("russian", "RU")]
    )

    for term in terms_to_try:
        norm_term = _normalize_alnum(term)
        if not norm_term:
            continue

        for lang, cc in locale_pairs:
            if cancel_event and cancel_event.is_set():
                return None

            url = (
                f"https://store.steampowered.com/api/storesearch/"
                f"?term={quote(term)}&l={lang}&cc={cc}"
            )
            resp = _paced_store_get(url, cancel_event=cancel_event)
            if not resp or resp.status_code != 200:
                continue

            try:
                data = resp.json()
            except Exception:
                continue

            items = data.get("items", []) if isinstance(data, dict) else []
            if not isinstance(items, list) or not items:
                continue

            valid_items = [itm for itm in items if isinstance(itm, dict) and itm.get("id")]
            if not valid_items:
                continue

            # 1. Exact normalized match
            for itm in valid_items:
                if _normalize_alnum(str(itm.get("name", ""))) == norm_term:
                    try:
                        appid = int(itm["id"])
                        _cache_set(cache_key, appid)
                        return appid
                    except (ValueError, TypeError):
                        pass

            # 2. Best non-DLC candidate closest in title length
            non_dlc = [
                itm
                for itm in valid_items
                if not any(kw in str(itm.get("name", "")).lower() for kw in DLC_SOUNDTRACK_KEYWORDS)
            ]
            pool = non_dlc if non_dlc else valid_items
            pool.sort(key=lambda itm: abs(len(str(itm.get("name", ""))) - len(term)))

            for chosen in pool:
                try:
                    appid = int(chosen["id"])
                    _cache_set(cache_key, appid)
                    return appid
                except (ValueError, TypeError):
                    continue

    _cache_set(cache_key, None)
    return None


def fetch_appdetails_assets(
    steam_appid: int,
    cancel_event: threading.Event | None = None,
) -> dict[str, str]:
    """Fetches backup official asset URLs from Valve's public appdetails endpoint."""
    assets: dict[str, str] = {}
    if steam_appid <= 0:
        return assets

    url = f"https://store.steampowered.com/api/appdetails?appids={steam_appid}&cc=US"
    resp = safe_requests_get(
        url,
        timeout=(3.0, 5.0),
        max_retries=1,
        max_bytes=MAX_JSON_BYTES,
        cancel_event=cancel_event,
    )
    if not resp or resp.status_code != 200:
        return assets

    try:
        raw = resp.json()
        app_info = raw.get(str(steam_appid)) if isinstance(raw, dict) else None
        if isinstance(app_info, dict) and app_info.get("success"):
            app_data = app_info.get("data")
            if isinstance(app_data, dict):
                if app_data.get("header_image"):
                    assets["header"] = str(app_data["header_image"])
                if app_data.get("capsule_image"):
                    assets["capsule"] = str(app_data["capsule_image"])
                bg = app_data.get("background_raw") or app_data.get("background")
                if bg:
                    assets["hero"] = str(bg)
    except Exception as exc:
        logger.debug("appdetails parse failed for %s: %s", steam_appid, exc)

    return assets


def _target_max_dimensions(dest_path: str, is_logo: bool) -> tuple[int, int] | None:
    low = os.path.basename(dest_path).lower()
    if is_logo:
        return (1280, 720)
    if low.endswith(("p.png", "p_thumb.png")):
        return (600, 900)
    if low.endswith("_hero.png"):
        return (1920, 620)
    if low.endswith(("_icon.png", "-icon.png")):
        return (256, 256)
    return (920, 430)


def convert_and_save_image(
    image_bytes: bytes,
    dest_path: str,
    is_logo: bool = False,
    min_size_bytes: int = 500,
) -> bool:
    """
    Verifies image integrity, normalizes color space & Steam Grid aspect ratio/size,
    and writes atomically as PNG via tempfile + os.replace.
    """
    if not image_bytes or len(image_bytes) < min_size_bytes:
        return False

    tmp_path: str | None = None
    try:
        # 1. Structural verification
        with io.BytesIO(image_bytes) as v_stream, Image.open(v_stream) as v_img:
            v_img.verify()

        # 2. Decode, convert, crop/resize, and save
        with io.BytesIO(image_bytes) as d_stream, Image.open(d_stream) as img:
            work_img: Image.Image = img
            owned_images: list[Image.Image] = []
            try:
                if is_logo:
                    if work_img.mode != "RGBA":
                        work_img = work_img.convert("RGBA")
                        owned_images.append(work_img)
                elif work_img.mode not in ("RGB", "RGBA"):
                    work_img = work_img.convert("RGB")
                    owned_images.append(work_img)

                # Enforce 2:3 centered crop for vertical Steam posters
                if dest_path.lower().endswith(("p.png", "p_thumb.png")) and not is_logo:
                    iw, ih = work_img.size
                    if iw > 0 and ih > 0:
                        target_ratio = 2.0 / 3.0
                        src_ratio = iw / ih
                        if abs(src_ratio - target_ratio) > 0.05:
                            if src_ratio > target_ratio:
                                crop_w = int(ih * target_ratio)
                                crop_x = (iw - crop_w) // 2
                                box = (crop_x, 0, crop_x + crop_w, ih)
                            else:
                                crop_h = int(iw / target_ratio)
                                crop_y = (ih - crop_h) // 2
                                box = (0, crop_y, iw, crop_y + crop_h)
                            work_img = work_img.crop(box)
                            owned_images.append(work_img)

                # Downscale oversized images so Steam grid folder stays fast & compact
                max_dims = _target_max_dimensions(dest_path, is_logo)
                if max_dims:
                    max_w, max_h = max_dims
                    iw, ih = work_img.size
                    if iw > max_w or ih > max_h:
                        work_img = work_img.copy()
                        work_img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
                        owned_images.append(work_img)

                dest_dir = os.path.dirname(os.path.abspath(dest_path))
                os.makedirs(dest_dir, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix="art_", suffix=".tmp")
                os.close(fd)
                work_img.save(tmp_path, format="PNG", optimize=True)
            finally:
                for extra in owned_images:
                    try:
                        extra.close()
                    except Exception:
                        pass

        if tmp_path and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
            if os.path.exists(dest_path):
                try:
                    mode = os.stat(dest_path).st_mode
                    if not (mode & stat.S_IWRITE):
                        os.chmod(dest_path, mode | stat.S_IWRITE)
                except OSError:
                    pass
            for attempt in range(4):
                try:
                    os.replace(tmp_path, dest_path)
                    return True
                except PermissionError:
                    if attempt < 3:
                        time.sleep(0.05)
                        continue
                    raise

        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False
    except Exception as exc:
        logger.debug("Image validation/conversion failed for %s: %s", dest_path, exc)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False


def copy_or_link_64bit(src_path: str, dest_path: str) -> None:
    """Copies artwork to its 64-bit / alternate Grid ID counterpart."""
    try:
        if not src_path or not dest_path:
            return
        if os.path.normcase(os.path.abspath(src_path)) == os.path.normcase(
            os.path.abspath(dest_path)
        ):
            return
        if os.path.isfile(src_path) and (
            not os.path.isfile(dest_path) or os.path.getsize(dest_path) == 0
        ):
            if os.path.exists(dest_path):
                try:
                    mode = os.stat(dest_path).st_mode
                    if not (mode & stat.S_IWRITE):
                        os.chmod(dest_path, mode | stat.S_IWRITE)
                except OSError:
                    pass
            shutil.copy2(src_path, dest_path)
    except OSError as exc:
        logger.debug("Failed to copy 64-bit artwork %s: %s", dest_path, exc)


def download_artwork_for_game(
    steam_appid: int | None,
    grid_id: int,
    grid_dir: str,
    game_folder: str = "",
    grid_id_64: int | None = None,
    steamgriddb_key: str | None = None,
    clean_name: str | None = None,
    custom_poster_path: str | None = None,
    cancel_event: threading.Event | None = None,
) -> int:
    """
    Downloads and saves Steam artwork set (poster, hero, logo, capsule, icon)
    for both 32-bit and 64-bit Steam Grid IDs.
    Priority: Custom poster -> SteamGridDB (if API key configured) -> Valve CDN -> Local files.
    """
    os.makedirs(grid_dir, exist_ok=True)
    saved_count = 0

    sgdb_assets: dict[str, str] = {}
    effective_key = resolve_sgdb_key(steamgriddb_key)
    if effective_key and not (cancel_event and cancel_event.is_set()):
        sgdb = SteamGridDBClient(effective_key)
        sgdb_id = (
            sgdb.get_game_by_steam_appid(steam_appid, cancel_event=cancel_event)
            if steam_appid
            else None
        )
        if not sgdb_id and clean_name:
            sgdb_id = sgdb.search_game(clean_name, cancel_event=cancel_event)
        if sgdb_id:
            sgdb_assets = sgdb.get_artwork_urls(sgdb_id, cancel_event=cancel_event)

    # Only fetch appdetails if Valve CDN URLs might need fallback
    appdetails_assets: dict[str, str] = {}
    if (
        steam_appid
        and not (sgdb_assets.get("hero") and sgdb_assets.get("capsule"))
        and not (cancel_event and cancel_event.is_set())
    ):
        appdetails_assets = fetch_appdetails_assets(steam_appid, cancel_event=cancel_event)

    poster_urls: list[str] = []
    if sgdb_assets.get("poster"):
        poster_urls.append(sgdb_assets["poster"])
    if steam_appid:
        poster_urls.extend(
            [
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/library_600x900.jpg",
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/library_600x900_2x.jpg",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_appid}/library_600x900.jpg",
                f"https://steamcdn-a.akamaihd.net/steam/apps/{steam_appid}/library_600x900.jpg",
            ]
        )

    hero_urls: list[str] = []
    if sgdb_assets.get("hero"):
        hero_urls.append(sgdb_assets["hero"])
    if steam_appid:
        hero_urls.extend(
            [
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/library_hero.jpg",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_appid}/library_hero.jpg",
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/page_bg_generated_v6b.jpg",
            ]
        )
        if "hero" in appdetails_assets:
            hero_urls.append(appdetails_assets["hero"])

    logo_urls: list[str] = []
    if sgdb_assets.get("logo"):
        logo_urls.append(sgdb_assets["logo"])
    if steam_appid:
        logo_urls.extend(
            [
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/logo.png",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_appid}/logo.png",
            ]
        )

    capsule_urls: list[str] = []
    if sgdb_assets.get("capsule"):
        capsule_urls.append(sgdb_assets["capsule"])
    if steam_appid:
        capsule_urls.extend(
            [
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/header.jpg",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_appid}/header.jpg",
                f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{steam_appid}/capsule_616x353.jpg",
            ]
        )
        if "header" in appdetails_assets:
            capsule_urls.append(appdetails_assets["header"])
        if "capsule" in appdetails_assets:
            capsule_urls.append(appdetails_assets["capsule"])

    icon_urls: list[str] = [sgdb_assets["icon"]] if sgdb_assets.get("icon") else []

    targets: dict[str, dict[str, Any]] = {
        "poster": {
            "dest": os.path.join(grid_dir, f"{grid_id}p.png"),
            "dest_64": os.path.join(grid_dir, f"{grid_id_64}p.png") if grid_id_64 else None,
            "dest_alt": None,
            "is_logo": False,
            "urls": poster_urls,
            "local_patterns": ("poster.png", "poster.jpg", "cover.png", "cover.jpg", "library_600x900.jpg"),
        },
        "hero": {
            "dest": os.path.join(grid_dir, f"{grid_id}_hero.png"),
            "dest_64": os.path.join(grid_dir, f"{grid_id_64}_hero.png") if grid_id_64 else None,
            "dest_alt": None,
            "is_logo": False,
            "urls": hero_urls,
            "local_patterns": ("hero.png", "hero.jpg", "banner.png", "banner.jpg", "background.jpg", "library_hero.jpg"),
        },
        "logo": {
            "dest": os.path.join(grid_dir, f"{grid_id}_logo.png"),
            "dest_64": os.path.join(grid_dir, f"{grid_id_64}_logo.png") if grid_id_64 else None,
            "dest_alt": None,
            "is_logo": True,
            "urls": logo_urls,
            "local_patterns": ("logo.png", "logo.ico", "clear_logo.png"),
        },
        "capsule": {
            "dest": os.path.join(grid_dir, f"{grid_id}.png"),
            "dest_64": os.path.join(grid_dir, f"{grid_id_64}.png") if grid_id_64 else None,
            "dest_alt": None,
            "is_logo": False,
            "urls": capsule_urls,
            "local_patterns": ("header.jpg", "header.png", "capsule.jpg", "capsule.png"),
        },
        "icon": {
            "dest": os.path.join(grid_dir, f"{grid_id}_icon.png"),
            "dest_64": os.path.join(grid_dir, f"{grid_id_64}_icon.png") if grid_id_64 else None,
            "dest_alt": os.path.join(grid_dir, f"{grid_id}-icon.png"),
            "is_logo": True,
            "urls": icon_urls,
            "local_patterns": ("icon.png", "icon.ico", "app.ico", "game.ico"),
        },
    }

    # Custom poster override takes highest priority
    custom_applied = False
    if custom_poster_path and os.path.isfile(custom_poster_path):
        p_dest = targets["poster"]["dest"]
        p_dest_64 = targets["poster"]["dest_64"]
        if is_safe_grid_path(p_dest, grid_dir):
            try:
                with open(custom_poster_path, "rb") as fh:
                    c_bytes = fh.read()
                if convert_and_save_image(c_bytes, p_dest, is_logo=False):
                    saved_count += 1
                    custom_applied = True
                    if p_dest_64 and is_safe_grid_path(p_dest_64, grid_dir):
                        copy_or_link_64bit(p_dest, p_dest_64)
            except OSError as exc:
                logger.warning("Failed applying custom poster %s: %s", custom_poster_path, exc)

    for art_type, info in targets.items():
        if cancel_event and cancel_event.is_set():
            break
        if art_type == "poster" and custom_applied:
            continue

        dest: str = info["dest"]
        dest_64: str | None = info["dest_64"]
        dest_alt: str | None = info["dest_alt"]

        if not is_safe_grid_path(dest, grid_dir):
            continue
        if dest_64 and not is_safe_grid_path(dest_64, grid_dir):
            dest_64 = None
        if dest_alt and not is_safe_grid_path(dest_alt, grid_dir):
            dest_alt = None

        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            saved_count += 1
            if dest_64:
                copy_or_link_64bit(dest, dest_64)
            if dest_alt:
                copy_or_link_64bit(dest, dest_alt)
            continue

        saved = False
        for art_url in info["urls"]:
            if cancel_event and cancel_event.is_set():
                break
            if not is_safe_artwork_url(art_url):
                continue
            resp = safe_requests_get(
                art_url,
                timeout=(3.0, 6.0),
                max_retries=1,
                cancel_event=cancel_event,
            )
            if (
                resp is not None
                and resp.status_code == 200
                and len(resp.content) >= 500
                and convert_and_save_image(resp.content, dest, is_logo=info["is_logo"])
            ):
                saved = True
                break

        if not saved and game_folder and os.path.isdir(game_folder):
            found_local = _find_local_artwork(game_folder, info["local_patterns"])
            if found_local:
                try:
                    with open(found_local, "rb") as fh:
                        raw_local = fh.read()
                    if convert_and_save_image(raw_local, dest, is_logo=info["is_logo"]):
                        saved = True
                except OSError:
                    pass

        if saved:
            saved_count += 1
            if dest_64:
                copy_or_link_64bit(dest, dest_64)
            if dest_alt:
                copy_or_link_64bit(dest, dest_alt)

    return saved_count


def _find_local_artwork(game_folder: str, patterns: tuple[str, ...]) -> str | None:
    pattern_set = {p.lower() for p in patterns}
    for name in patterns:
        cand = os.path.join(game_folder, name)
        if os.path.isfile(cand) and os.path.getsize(cand) > 0:
            return cand

    base_depth = len(os.path.normpath(game_folder).rstrip(os.sep).split(os.sep))
    for root, dirs, files in os.walk(game_folder, followlinks=False):
        depth = len(os.path.normpath(root).rstrip(os.sep).split(os.sep)) - base_depth
        if depth > 2:
            dirs.clear()
            continue
        for fname in files:
            if fname.lower() in pattern_set:
                full = os.path.join(root, fname)
                try:
                    if os.path.getsize(full) > 0:
                        return full
                except OSError:
                    continue
    return None


def fetch_cover_variants(
    clean_name: str,
    game_folder: str = "",
    sgdb_key: str | None = None,
    lang: str = "en",
    local_source_label: str = "Local",
    cancel_event: threading.Event | None = None,
) -> list[CoverVariant]:
    """Fetches selectable poster variants from local folder, Steam Store, and SteamGridDB."""
    variants: list[CoverVariant] = []
    seen_urls: set[str] = set()

    # 1. Local artwork candidates
    if game_folder and os.path.isdir(game_folder):
        base_depth = len(os.path.normpath(game_folder).rstrip(os.sep).split(os.sep))
        for root, dirs, files in os.walk(game_folder, followlinks=False):
            if cancel_event and cancel_event.is_set():
                return variants
            depth = len(os.path.normpath(root).rstrip(os.sep).split(os.sep)) - base_depth
            if depth > 2:
                dirs.clear()
                continue
            for fname in files:
                ext = os.path.splitext(fname)[1].lower()
                if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                    continue
                low = fname.lower()
                if any(
                    k in low
                    for k in ("cover", "poster", "boxart", "folder", "grid", "capsule", "artwork")
                ):
                    full = os.path.join(root, fname)
                    try:
                        if os.path.isfile(full) and os.path.getsize(full) > 1024:
                            variants.append(
                                CoverVariant(source=local_source_label, url=full, is_local=True)
                            )
                            if len(variants) >= 2:
                                break
                    except OSError:
                        continue
            if len(variants) >= 2:
                break

    if cancel_event and cancel_event.is_set():
        return variants

    # 2. Steam Storefront candidates using active language
    store_lang = "russian" if lang == "ru" else "english"
    store_cc = "RU" if lang == "ru" else "US"
    search_url = (
        f"https://store.steampowered.com/api/storesearch/"
        f"?term={quote(clean_name.strip())}&l={store_lang}&cc={store_cc}"
    )
    resp = _paced_store_get(search_url, cancel_event=cancel_event)
    if resp and resp.status_code == 200:
        try:
            data = resp.json()
            items = data.get("items", []) if isinstance(data, dict) else []
            non_dlc = [
                itm
                for itm in items
                if isinstance(itm, dict)
                and not any(kw in str(itm.get("name", "")).lower() for kw in DLC_SOUNDTRACK_KEYWORDS)
            ]
            pool = non_dlc[:4] if non_dlc else [i for i in items[:3] if isinstance(i, dict)]
            for itm in pool:
                if cancel_event and cancel_event.is_set():
                    return variants
                aid = itm.get("id")
                gname = str(itm.get("name") or clean_name)
                if not aid:
                    continue
                p_url = f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{aid}/library_600x900.jpg"
                if p_url in seen_urls or not is_safe_artwork_url(p_url):
                    continue
                seen_urls.add(p_url)
                img_resp = safe_requests_get(
                    p_url,
                    timeout=(2.5, 4.5),
                    max_retries=1,
                    cancel_event=cancel_event,
                )
                if img_resp and img_resp.status_code == 200 and len(img_resp.content) >= 500:
                    variants.append(
                        CoverVariant(
                            source=f"Steam: {gname}",
                            url=p_url,
                            thumb_bytes=img_resp.content,
                            is_local=False,
                            appid=int(aid),
                        )
                    )
        except Exception as exc:
            logger.debug("Store cover variants error: %s", exc)

    if cancel_event and cancel_event.is_set():
        return variants

    # 3. SteamGridDB candidates (if API key configured)
    effective_key = resolve_sgdb_key(sgdb_key)
    if effective_key:
        sgdb = SteamGridDBClient(effective_key)
        for cand in sgdb.get_poster_candidates(clean_name, limit=4, cancel_event=cancel_event):
            if cancel_event and cancel_event.is_set():
                return variants
            g_url = cand["url"]
            thumb_url = cand["thumb"]
            if g_url in seen_urls:
                continue
            seen_urls.add(g_url)
            thumb_resp = safe_requests_get(
                thumb_url,
                headers=sgdb._headers(),
                timeout=(2.5, 4.5),
                max_retries=1,
                cancel_event=cancel_event,
            )
            t_bytes = (
                thumb_resp.content
                if (thumb_resp and thumb_resp.status_code == 200 and len(thumb_resp.content) >= 500)
                else None
            )
            variants.append(
                CoverVariant(
                    source="SteamGridDB",
                    url=g_url,
                    thumb_url=thumb_url,
                    thumb_bytes=t_bytes,
                    is_local=False,
                )
            )

    return variants
