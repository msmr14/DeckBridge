"""Tests for SSRF pre-hop validation, image normalization, and Steam Store search."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from deckbridge.core.artwork import (
    clear_store_appid_cache,
    convert_and_save_image,
    download_artwork_for_game,
    is_safe_artwork_url,
    safe_requests_get,
    search_steam_store_appid,
)


def _make_png_bytes(width: int, height: int, mode: str = "RGB") -> bytes:
    buf = io.BytesIO()
    img = Image.new(mode, (width, height), color=(120, 80, 200))
    # Add non-uniform stripes so PNG payload is > 500 bytes
    for x in range(0, width, 4):
        for y in range(0, height, 4):
            img.putpixel((x, y), (x % 256, y % 256, (x + y) % 256))
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_ssrf_url_validation_and_pre_hop_redirect_blocking() -> None:
    assert is_safe_artwork_url("https://shared.cloudflare.steamstatic.com/a.jpg") is True
    assert is_safe_artwork_url("https://cdn2.steamgriddb.com/thumb.png") is True
    assert is_safe_artwork_url("http://shared.cloudflare.steamstatic.com/a.jpg") is False
    assert is_safe_artwork_url("https://169.254.169.254/latest/meta-data/") is False
    assert is_safe_artwork_url("https://user:pass@store.steampowered.com/api") is False
    assert is_safe_artwork_url("https://store.steampowered.com:8443/api") is False

    # Pre-hop check: if Valve CDN redirects to an internal IP, the second hop must NEVER be requested
    redirect_resp = MagicMock()
    redirect_resp.status_code = 302
    redirect_resp.headers = {"Location": "http://127.0.0.1:8080/secret"}
    redirect_resp.close = MagicMock()

    mock_session = MagicMock()
    mock_session.get.return_value = redirect_resp

    with patch("deckbridge.core.artwork._get_session", return_value=mock_session):
        res = safe_requests_get(
            "https://shared.cloudflare.steamstatic.com/test.jpg",
            max_retries=0,
        )

    assert res is None
    assert mock_session.get.call_count == 1  # Never connected to 127.0.0.1!


def test_safe_requests_get_enforces_max_bytes() -> None:
    big_resp = MagicMock()
    big_resp.status_code = 200
    big_resp.headers = {}
    big_resp.iter_content.return_value = [b"x" * 1024, b"y" * 1024]
    big_resp.close = MagicMock()

    mock_session = MagicMock()
    mock_session.get.return_value = big_resp

    with patch("deckbridge.core.artwork._get_session", return_value=mock_session):
        res = safe_requests_get(
            "https://shared.cloudflare.steamstatic.com/huge.jpg",
            max_retries=0,
            max_bytes=1500,
        )
    assert res is None


def test_convert_and_save_image_crops_and_downscales_posters_and_rejects_corrupt(tmp_path: Path) -> None:
    # Oversized square image (1200x1200) -> cropped to 2:3 and downscaled to max 600x900
    square_bytes = _make_png_bytes(1200, 1200, mode="RGB")
    poster_dest = tmp_path / "2147483649p.png"
    assert convert_and_save_image(square_bytes, str(poster_dest), is_logo=False) is True

    with Image.open(poster_dest) as out:
        assert out.size == (600, 900)
        assert out.format == "PNG"

    # Logo preserves RGBA
    logo_bytes = _make_png_bytes(300, 150, mode="RGB")
    logo_dest = tmp_path / "2147483649_logo.png"
    assert convert_and_save_image(logo_bytes, str(logo_dest), is_logo=True) is True
    with Image.open(logo_dest) as out_logo:
        assert out_logo.mode == "RGBA"

    # Corrupt / tiny payloads rejected without leaving temp files
    bad_dest = tmp_path / "badp.png"
    assert convert_and_save_image(b"not an image" * 100, str(bad_dest)) is False
    assert not bad_dest.exists()
    assert convert_and_save_image(b"", str(bad_dest)) is False


def test_store_search_filters_dlc_and_caches() -> None:
    clear_store_appid_cache()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "items": [
            {"id": 999999, "name": "Hades Original Soundtrack"},
            {"id": 1145360, "name": "Hades"},
        ]
    }

    with patch("deckbridge.core.artwork._paced_store_get", return_value=mock_resp) as mock_get:
        appid1 = search_steam_store_appid("Hades")
        appid2 = search_steam_store_appid("Hades")

    assert appid1 == 1145360
    assert appid2 == 1145360
    assert mock_get.call_count == 1  # Cached on second call


def test_download_artwork_applies_custom_poster_and_local_fallback(tmp_path: Path) -> None:
    grid_dir = tmp_path / "grid"
    game_dir = tmp_path / "MyGame"
    game_dir.mkdir()

    custom_poster = tmp_path / "my_custom.png"
    custom_poster.write_bytes(_make_png_bytes(600, 900))
    (game_dir / "hero.png").write_bytes(_make_png_bytes(800, 300))

    grid_id = 2147483650
    grid_id_64 = (grid_id << 32) | 0x02000000

    with patch("deckbridge.core.artwork.safe_requests_get", return_value=None):
        count = download_artwork_for_game(
            steam_appid=None,
            grid_id=grid_id,
            grid_dir=str(grid_dir),
            game_folder=str(game_dir),
            grid_id_64=grid_id_64,
            custom_poster_path=str(custom_poster),
        )

    assert count == 2
    assert (grid_dir / f"{grid_id}p.png").is_file()
    assert (grid_dir / f"{grid_id_64}p.png").is_file()
    assert (grid_dir / f"{grid_id}_hero.png").is_file()
