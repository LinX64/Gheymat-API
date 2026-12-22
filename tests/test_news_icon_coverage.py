import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import gheymat_snapshot as snapshot


def test_icons_are_fetched_for_every_story_top_first(tmp_path, monkeypatch):
    doc = {"items": [{"id": "a", "url": "https://a.example/1"},
                     {"id": "b", "url": "https://b.example/2"},
                     {"id": "c", "url": "https://c.example/3"}]}
    asked = []
    monkeypatch.setattr(snapshot, "load_published", lambda *args: doc)
    monkeypatch.setattr(snapshot.news_icons, "refresh", lambda state, urls, now: asked.extend(urls) or {})
    monkeypatch.setattr(snapshot.news_summary, "update", lambda *args: None)
    monkeypatch.setattr(snapshot, "write", lambda *args: None)

    snapshot.enrich_news(tmp_path, {"top": ["c"]}, time.monotonic() + 600)

    assert asked[0] == "https://c.example/3"
    assert set(asked) == {item["url"] for item in doc["items"]}
