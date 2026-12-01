"""Tests for binary shortcuts.vdf store, Steam ID math, and 3-gen backup rotation."""

from __future__ import annotations

import ctypes
from pathlib import Path

import vdf

from deckbridge.core.models import DiscoveredGame
from deckbridge.core.vdf_store import (
    backup_shortcuts_file,
    build_shortcut_entry,
    calculate_steam_ids,
    is_safe_grid_path,
    is_safe_steam_user_id,
    load_shortcuts_vdf,
    save_shortcuts_vdf,
    verify_shortcuts_integrity,
)


def test_calculate_steam_ids_signed_unsigned_and_normalization() -> None:
    g1, vdf1, g64_1 = calculate_steam_ids('  "/games/Hades//Hades.exe"  ', "Hades")
    g2, vdf2, g64_2 = calculate_steam_ids("/games/Hades/Hades.exe", "Hades")

    assert g1 == g2
    assert vdf1 == vdf2
    assert g64_1 == g64_2
    assert g1 & 0x80000000 == 0x80000000
    assert vdf1 == int(ctypes.c_int32(g1).value)
    assert vdf1 < 0
    assert g64_1 == ((g1 << 32) | 0x02000000)


def test_vdf_roundtrip_null_sanitization_and_integrity(tmp_path: Path) -> None:
    shortcuts_path = tmp_path / "shortcuts.vdf"
    game = DiscoveredGame(
        name="Ведьмак 3\0",
        exe_path=str(tmp_path / "witcher3.exe"),
        start_dir=str(tmp_path),
        source="GOG",
        launch_options="--skip-intro\0",
    )
    entry = build_shortcut_entry(game, icon_path=str(tmp_path / "icon.png"))
    payload = {"shortcuts": {"0": entry}}

    assert save_shortcuts_vdf(str(shortcuts_path), payload) is True
    loaded = load_shortcuts_vdf(str(shortcuts_path))
    assert "0" in loaded["shortcuts"]
    saved_entry = loaded["shortcuts"]["0"]
    assert saved_entry["AppName"] == "Ведьмак 3"
    assert saved_entry["LaunchOptions"] == "--skip-intro"
    assert saved_entry["tags"]["0"] == "GOG"
    assert saved_entry["appid"] == game.vdf_appid

    ok, msg = verify_shortcuts_integrity(str(shortcuts_path))
    assert ok is True, msg


def test_load_shortcuts_vdf_handles_empty_and_corrupt_files(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.vdf"
    empty_file.write_bytes(b"")
    assert load_shortcuts_vdf(str(empty_file)) == {"shortcuts": {}}

    corrupt_file = tmp_path / "corrupt.vdf"
    corrupt_file.write_bytes(b"\xff\xfe\x01\x02corrupt")
    assert load_shortcuts_vdf(str(corrupt_file)) == {"shortcuts": {}}


def test_backup_shortcuts_3_generation_rotation_and_zero_byte_guard(tmp_path: Path) -> None:
    vdf_path = tmp_path / "shortcuts.vdf"

    for gen in range(1, 5):
        data = {"shortcuts": {"0": {"AppName": f"Gen {gen}", "Exe": f'"g{gen}.exe"', "appid": -gen}}}
        save_shortcuts_vdf(str(vdf_path), data)
        bak = backup_shortcuts_file(str(vdf_path))
        assert bak == f"{vdf_path}.bak"

    assert (tmp_path / "shortcuts.vdf.bak").is_file()
    assert (tmp_path / "shortcuts.vdf.bak.1").is_file()
    assert (tmp_path / "shortcuts.vdf.bak.2").is_file()
    assert (tmp_path / "shortcuts.vdf.bak.3").is_file()

    # Verify latest backup has Gen 4 and oldest has Gen 1
    assert vdf.binary_loads((tmp_path / "shortcuts.vdf.bak").read_bytes())["shortcuts"]["0"]["AppName"] == "Gen 4"
    assert vdf.binary_loads((tmp_path / "shortcuts.vdf.bak.3").read_bytes())["shortcuts"]["0"]["AppName"] == "Gen 1"

    # Zero-byte file must NOT overwrite valid backups
    vdf_path.write_bytes(b"")
    assert backup_shortcuts_file(str(vdf_path)) is None
    assert vdf.binary_loads((tmp_path / "shortcuts.vdf.bak").read_bytes())["shortcuts"]["0"]["AppName"] == "Gen 4"


def test_path_and_user_id_security_guards(tmp_path: Path) -> None:
    grid_dir = tmp_path / "grid"
    grid_dir.mkdir()

    assert is_safe_steam_user_id("12345678") is True
    assert is_safe_steam_user_id("../../evil") is False
    assert is_safe_steam_user_id("") is False
    assert is_safe_steam_user_id(None) is False

    assert is_safe_grid_path(str(grid_dir / "2147483649p.png"), str(grid_dir)) is True
    assert is_safe_grid_path(str(grid_dir / "2147483649_hero.png"), str(grid_dir)) is True
    assert is_safe_grid_path(str(grid_dir / ".." / "shortcuts.vdf"), str(grid_dir)) is False
    assert is_safe_grid_path(str(grid_dir / "evil.sh"), str(grid_dir)) is False
