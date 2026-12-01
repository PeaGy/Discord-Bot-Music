"""Regression: product copy should say Peto, not legacy Tracen/Jukebox branding."""

from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "audio_cache",
    "temp_downloads",
    "limbus_gacha_art_cache",
    "node_modules",
}
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".yml", ".yaml", ".json", ".html", ".css", ".js"}
LEGACY_MARKERS = ("tracen", "jukebox")


def _iter_source_files():
    self_path = Path(__file__).resolve()
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if path.resolve() == self_path:
            # This file intentionally names the legacy markers under test.
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        # Secrets / local env samples may mention anything; keep branding scan on code/docs.
        if path.name.startswith(".env"):
            continue
        yield path


class BrandingRegressionTests(unittest.TestCase):
    def test_no_legacy_tracen_jukebox_branding(self):
        hits: list[str] = []
        for path in _iter_source_files():
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            lower = text.lower()
            if any(marker in lower for marker in LEGACY_MARKERS):
                rel = path.relative_to(ROOT).as_posix()
                hits.append(rel)
        self.assertEqual(
            hits,
            [],
            "Legacy Tracen/Jukebox branding still present in: " + ", ".join(hits),
        )

    def test_study_mode_export_footer_uses_peto(self):
        source = (ROOT / "study_mode.py").read_text(encoding="utf-8")
        self.assertIn('"Peto • Study Mode"', source)
        self.assertNotIn("Tracen", source)
        self.assertNotIn("Jukebox", source)


if __name__ == "__main__":
    unittest.main()
