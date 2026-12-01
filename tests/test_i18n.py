"""Tests for i18n completeness, placeholder parity, and zero PyQt6 dependency."""

from __future__ import annotations

import pathlib
import re
import string
import subprocess
import sys

from deckbridge.core.i18n import LANGUAGES, TRANSLATIONS, I18NManager, tr


def _extract_placeholders(text: str) -> set[str]:
    return {
        fname
        for _, fname, _, _ in string.Formatter().parse(text)
        if fname is not None
    }


def test_i18n_has_zero_pyqt6_dependency() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from deckbridge.core.i18n import tr; "
            "assert 'PyQt6' not in sys.modules; print(tr('nav_home'))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip()


def test_all_languages_have_complete_key_and_placeholder_parity() -> None:
    expected_langs = set(LANGUAGES.keys()) - {"auto"}
    assert set(TRANSLATIONS.keys()) == expected_langs

    en_keys = set(TRANSLATIONS["en"].keys())
    for lang, table in TRANSLATIONS.items():
        missing = en_keys - set(table.keys())
        extra = set(table.keys()) - en_keys
        assert not missing, f"Language '{lang}' missing keys: {sorted(missing)}"
        assert not extra, f"Language '{lang}' has extra keys: {sorted(extra)}"

        for key in en_keys:
            en_ph = _extract_placeholders(TRANSLATIONS["en"][key])
            lang_ph = _extract_placeholders(table[key])
            assert en_ph == lang_ph, (
                f"Placeholder mismatch for '{key}' in '{lang}': {lang_ph} != {en_ph}"
            )


def test_every_tr_key_referenced_in_source_exists() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent / "deckbridge"
    used_keys: set[str] = set()
    for py_file in root.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for match in re.finditer(r'\btr\(\s*["\']([^"\']+)["\']', content):
            used_keys.add(match.group(1))

    missing = used_keys - set(TRANSLATIONS["en"].keys())
    assert not missing, f"Source references undefined i18n keys: {sorted(missing)}"

    mgr = I18NManager.instance()
    mgr.set_language("ru")
    assert "2" in tr("info_sync_success_msg", added=2, downloaded=4)
    mgr.set_language("en")
    assert "2" in tr("info_sync_success_msg", added=2, downloaded=4)
