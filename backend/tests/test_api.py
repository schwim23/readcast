from __future__ import annotations

from fastapi.testclient import TestClient

from readcast.summarize import SummaryError
from tests.conftest import FakeSummarizer

URL = "https://news.example.com/battery"


def drain(app) -> None:
    while app.state.worker.run_once():
        pass


def test_health_needs_no_token(app):
    with TestClient(app) as c:
        r = c.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_api_rejects_missing_and_wrong_token(app):
    with TestClient(app) as c:
        assert c.get("/api/articles").status_code == 401
        r = c.get("/api/articles", headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401


def test_save_then_process_end_to_end(client, app):
    r = client.post("/api/articles", json={"url": URL})
    assert r.status_code == 201
    art = r.json()
    assert art["status"] == "queued"

    drain(app)

    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready", art["error"]
    assert art["title"] == "A battery that charges in five minutes"
    assert art["site_name"] == "Example News"
    assert art["word_count"] > 100
    assert art["reading_minutes"] >= 1
    assert art["summary"].startswith("The gist.")
    assert art["audio_full"]["seconds"] > 0
    assert art["audio_summary"]["seconds"] > 0
    assert art["audio_full"]["url"] == f"/api/articles/{art['id']}/audio/full"

    text = client.get(f"/api/articles/{art['id']}/text")
    assert text.status_code == 200
    assert "Dr. Ana Ruiz" in text.text
    assert "Subscribe" not in text.text  # page chrome is gone

    audio = client.get(art["audio_full"]["url"])
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/mp4"
    assert int(audio.headers["content-length"]) == art["audio_full"]["bytes"]


def test_audio_supports_range_requests_for_streaming(client, app):
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    r = client.get(f"/api/articles/{art['id']}/audio/full", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert len(r.content) == 100
    assert r.headers["content-range"].startswith("bytes 0-99/")


def test_spoken_article_starts_with_title_and_byline(client, app, deps):
    client.post("/api/articles", json={"url": URL})
    drain(app)
    spoken = " ".join(deps.engine.calls)
    assert spoken.startswith("Summary of A battery that charges in five minutes.")
    assert "A battery that charges in five minutes. By Jamie Chen from Example News." in spoken


def test_same_link_is_not_saved_twice(client):
    a = client.post("/api/articles", json={"url": URL + "?utm_source=twitter"})
    b = client.post("/api/articles", json={"url": URL + "/"})
    assert a.status_code == 201 and b.status_code == 200
    assert a.json()["id"] == b.json()["id"]
    assert client.get("/api/articles").json()["total"] == 1


def test_failed_fetch_marks_article_failed_and_retry_requeues(client, app):
    art = client.post("/api/articles", json={"url": "https://news.example.com/missing"}).json()
    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "failed"
    assert "404" in art["error"]

    r = client.post(f"/api/articles/{art['id']}/retry")
    assert r.json()["status"] == "queued"


def test_summary_failure_still_produces_full_audio(client, app, deps):
    deps.summarizer = FakeSummarizer(error=SummaryError("Claude rejected the API key."))
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready"
    assert art["summary"] is None
    assert art["summary_error"] == "Claude rejected the API key."
    assert art["audio_summary"] is None
    assert art["audio_full"] is not None


def test_patch_read_and_progress_and_unread_filter(client, app):
    art = client.post("/api/articles", json={"url": URL}).json()
    r = client.patch(f"/api/articles/{art['id']}", json={"is_read": True, "progress_seconds": 42.5})
    assert r.json()["is_read"] is True
    assert r.json()["progress_seconds"] == 42.5
    assert client.get("/api/articles?unread=true").json()["total"] == 0


def test_delete_removes_row_and_files(client, app, settings):
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    folder = settings.articles_dir / art["id"]
    assert folder.is_dir()
    assert client.delete(f"/api/articles/{art['id']}").status_code == 204
    assert client.get(f"/api/articles/{art['id']}").status_code == 404
    assert not folder.exists()


def test_rejects_non_http_links(client):
    assert client.post("/api/articles", json={"url": "ftp://example.com/x"}).status_code == 422
    assert client.post("/api/articles", json={"url": "not a url"}).status_code == 422


def test_bad_audio_kind_is_404(client):
    art = client.post("/api/articles", json={"url": URL}).json()
    assert client.get(f"/api/articles/{art['id']}/audio/../../etc").status_code == 404
    assert client.get(f"/api/articles/{art['id']}/audio/podcast").status_code == 404


def test_favicons_served_without_auth(client):
    for path, kind in [("/favicon.ico", "image/x-icon"), ("/favicon.svg", "image/svg+xml"),
                       ("/apple-touch-icon.png", "image/png")]:
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith(kind)
        assert len(r.content) > 100
