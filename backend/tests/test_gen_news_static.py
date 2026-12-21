"""scripts/gen_news_static.py: the committed Rust news blob must stay
byte-identical to what the generator emits from the Python sources, so a
catalog refresh can never strand the Rust side again (it did once, pre-#84).
"""

import json
import re
import subprocess
import sys
from pathlib import Path

from app.news_data.debt_ceiling_data import DEBT_CEILING_HISTORY
from app.news_data.news_categories import NEWS_CATEGORIES
from app.news_data.news_sources import NEWS_SOURCES
from app.news_data.video_sources import VIDEO_SOURCES
from app.news_routers.news_tts_router import _CHILD_VOICE_IDS, _MALE_VOICE_IDS, TTS_VOICES

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "gen_news_static.py"
GENERATED = REPO_ROOT / "backend-rs" / "src" / "routes" / "news_static.rs"


def test_news_static_rs_matches_generator_output():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=REPO_ROOT, capture_output=True, check=True
    )
    assert result.stdout == GENERATED.read_bytes(), (
        "backend-rs/src/routes/news_static.rs is stale: regenerate with "
        "`backend/venv/bin/python scripts/gen_news_static.py > "
        "backend-rs/src/routes/news_static.rs`"
    )


def test_news_static_blob_matches_python_sources():
    blob = re.search(rb'static BLOB: &str = r#"(.*)"#;', GENERATED.read_bytes(), re.S).group(1)
    data = json.loads(blob)
    assert list(data) == [
        "categories",
        "news_sources",
        "news_source_order",
        "video_sources",
        "video_source_order",
        "tts_voice_order",
        "tts_voices",
        "male_voices",
        "child_voices",
        "debt_history",
    ]
    assert data["categories"] == NEWS_CATEGORIES
    assert data["news_sources"] == NEWS_SOURCES
    assert data["news_source_order"] == list(NEWS_SOURCES)
    assert data["video_sources"] == VIDEO_SOURCES
    assert data["video_source_order"] == list(VIDEO_SOURCES)
    assert data["tts_voice_order"] == list(TTS_VOICES)
    assert data["tts_voices"] == TTS_VOICES
    assert data["male_voices"] == sorted(_MALE_VOICE_IDS)
    assert data["child_voices"] == sorted(_CHILD_VOICE_IDS)
    assert data["debt_history"] == DEBT_CEILING_HISTORY
