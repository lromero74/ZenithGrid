#!/usr/bin/env python3
"""Generate backend-rs/src/routes/news_static.rs from the Python news sources.

Usage (repo root):
    backend/venv/bin/python scripts/gen_news_static.py > backend-rs/src/routes/news_static.rs
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.news_data.debt_ceiling_data import DEBT_CEILING_HISTORY  # noqa: E402
from app.news_data.news_categories import NEWS_CATEGORIES  # noqa: E402
from app.news_data.news_sources import NEWS_SOURCES  # noqa: E402
from app.news_data.video_sources import VIDEO_SOURCES  # noqa: E402
from app.news_routers.news_tts_router import (  # noqa: E402
    _CHILD_VOICE_IDS,
    _MALE_VOICE_IDS,
    TTS_VOICES,
)

HEADER = """\
//! Static news data, generated from the Python sources — DO NOT EDIT.
//!
//! Regenerate with: `backend/venv/bin/python scripts/gen_news_static.py >
//! backend-rs/src/routes/news_static.rs` (repo root). Covers
//! `app/news_data/news_categories.py` (NEWS_CATEGORIES),
//! `app/news_data/news_sources.py` (NEWS_SOURCES),
//! `app/news_data/video_sources.py` (VIDEO_SOURCES),
//! `app/news_routers/news_tts_router.py` (TTS_VOICES and the
//! gender/child sets behind `build_tts_voice_catalog`), and
//! `app/news_data/debt_ceiling_data.py` (DEBT_CEILING_HISTORY).

use std::sync::LazyLock;

use serde_json::Value;

"""

FOOTER = """

pub static DATA: LazyLock<Value> =
    LazyLock::new(|| serde_json::from_str(BLOB).expect("news static data"));
"""


def main() -> None:
    data = {
        "categories": NEWS_CATEGORIES,
        "news_sources": NEWS_SOURCES,
        "news_source_order": list(NEWS_SOURCES),
        "video_sources": VIDEO_SOURCES,
        "video_source_order": list(VIDEO_SOURCES),
        "tts_voice_order": list(TTS_VOICES),
        "tts_voices": TTS_VOICES,
        "male_voices": sorted(_MALE_VOICE_IDS),
        "child_voices": sorted(_CHILD_VOICE_IDS),
        "debt_history": DEBT_CEILING_HISTORY,
    }
    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write(HEADER + 'static BLOB: &str = r#"' + blob + '"#;' + FOOTER)


if __name__ == "__main__":
    main()
