import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "static" / "i18n.json").read_text(encoding="utf-8"))
APP_JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

# Strings that are product or brand names in both languages.
SAME_ALLOWED = {"source.drive", "source.onedrive"}


def test_every_ui_string_has_english_and_thai():
    english = CATALOG["en"]
    thai = CATALOG["th"]
    assert set(english) == set(thai)
    assert english and thai
    for key, value in english.items():
        assert isinstance(value, str) and value.strip(), key
        translated = thai[key]
        assert isinstance(translated, str) and translated.strip(), key
        if key not in SAME_ALLOWED:
            assert translated != value, key
        if key not in SAME_ALLOWED:
            assert re.search(r"[\u0e00-\u0e7f]", translated), key

    used = set(re.findall(r'\bt\(\s*"([a-zA-Z0-9_.]+)"', APP_JS))
    required = {
        "status.queued",
        "status.extracting",
        "status.ocr",
        "status.ocrPage",
        "status.indexing",
        "status.ready",
        "status.error",
        "action.retry",
        "note.one",
        "note.many",
        "confirm.deleteMany",
        "bulk.deleteMany",
    }
    missing = (used | required) - set(english)
    assert not missing, sorted(missing)
