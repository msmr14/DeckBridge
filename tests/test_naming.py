"""Tests for game title cleaning, folder parsing, and executable discovery."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from deckbridge.core.naming import (
    clean_game_name,
    find_best_game_exe,
    is_valid_executable,
    parse_folder_list,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Cyberpunk 2077 [GOG] v2.12", "Cyberpunk 2077"),
        ("Hades II [DRM-Free] - RUNE", "Hades II"),
        ("Elden.Ring.v1.12.build.12345-CODEX", "Elden Ring"),
        ("Spider-Man", "Spider-Man"),
        ("Half-Life 2", "Half-Life 2"),
        ("X-COM", "X-COM"),
        ("Pac-Man Championship Edition", "Pac-Man Championship Edition"),
        ("Watch Dogs - Legion", "Watch Dogs - Legion"),
        ("Ведьмак 3 [Portable] (2024)", "Ведьмак 3"),
        ("   ", "Unknown Game"),
        ("[GOG]", "[GOG]"),
    ],
)
def test_clean_game_name_preserves_hyphens_and_strips_release_tags(raw: str, expected: str) -> None:
    assert clean_game_name(raw) == expected


def test_parse_folder_list_handles_separators_and_deduplicates(tmp_path: Path) -> None:
    d1 = tmp_path / "GamesA"
    d2 = tmp_path / "GamesB"
    d1.mkdir()
    d2.mkdir()

    parsed = parse_folder_list([f"{d1};{d2}", str(d1)])
    assert len(parsed) == 2
    assert str(d1) in parsed
    assert str(d2) in parsed


def test_is_valid_executable_filters_junk_and_linux_non_exec() -> None:
    with patch("deckbridge.core.naming.sys.platform", "win32"):
        assert is_valid_executable("Cyberpunk2077.exe", "Cyberpunk 2077") is True
        assert is_valid_executable("witcher3.exe", "The Witcher 3") is True
        assert is_valid_executable("ac_origins.exe", "Assassin's Creed Origins") is True
        assert is_valid_executable("steamworld_dig.exe", "SteamWorld Dig") is True
        assert is_valid_executable("itch.exe") is False
        assert is_valid_executable("origin.exe") is False
        assert is_valid_executable("steam.exe") is False
        assert is_valid_executable("unins000.exe") is False
        assert is_valid_executable("UnityCrashHandler64.exe") is False
        assert is_valid_executable("DXSETUP.exe") is False
        assert is_valid_executable("vcredist_x64.exe") is False
        assert is_valid_executable("EpicGamesLauncher.exe") is False
        assert is_valid_executable("readme.txt") is False
        assert is_valid_executable("CrashBandicoot.exe", "Crash Bandicoot") is True

    with patch("deckbridge.core.naming.sys.platform", "linux"):
        assert is_valid_executable("Hades2.exe", "Hades II") is True
        assert is_valid_executable("start.sh", "Celeste") is True
        assert is_valid_executable("Celeste.bin.x86_64", "Celeste") is True
        assert is_valid_executable("README") is False
        assert is_valid_executable("LICENSE") is False
        assert is_valid_executable("Makefile") is False
        assert is_valid_executable(".hidden") is False
        assert is_valid_executable("game_binary", "Game") is True


def test_find_best_game_exe_prefers_exact_shallow_match_and_validates_elf(tmp_path: Path) -> None:
    game_dir = tmp_path / "Hades II"
    sub_dir = game_dir / "Binaries" / "Win64"
    sub_dir.mkdir(parents=True)

    root_exe = game_dir / "HadesII.exe"
    shipping_exe = sub_dir / "HadesII-Win64-Shipping.exe"
    junk_exe = game_dir / "unins000.exe"
    plain_text = game_dir / "NOTES"

    root_exe.write_bytes(b"MZ" + b"\x00" * 1024)
    shipping_exe.write_bytes(b"MZ" + b"\x00" * 50_000)
    junk_exe.write_bytes(b"MZ" + b"\x00" * 99_999)
    plain_text.write_text("plain text file, not ELF", encoding="utf-8")

    best = find_best_game_exe(str(game_dir), "Hades II")
    assert best is not None
    assert best["name"] == "HadesII.exe"

    # Linux native ELF binary without extension must be discovered while plain text is ignored
    native_dir = tmp_path / "Celeste"
    native_dir.mkdir()
    (native_dir / "data_notes").write_text("not executable", encoding="utf-8")
    elf_bin = native_dir / "Celeste"
    elf_bin.write_bytes(b"\x7fELF" + b"\x00" * 4096)

    with patch("deckbridge.core.naming.sys.platform", "linux"):
        best_native = find_best_game_exe(str(native_dir), "Celeste")
    assert best_native is not None
    assert best_native["name"] == "Celeste"
