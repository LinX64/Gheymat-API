import pathlib
import sys
import time
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import price_story_post as post

NOON = datetime(2026, 12, 25, 8, 33, tzinfo=timezone.utc)
EVENING = datetime(2026, 12, 25, 17, 3, tzinfo=timezone.utc)


class Reply:
    def __init__(self, body=None, status=200, kind="image/jpeg"):
        self.body, self.status_code, self.headers = body, status, {"Content-Type": kind}

    def json(self):
        return self.body


class Http:
    def __init__(self, stories=(), image=None, states=("IN_PROGRESS", "FINISHED"), fail=None, fails=99):
        self.stories, self.image, self.states, self.fail, self.fails = stories, image or Reply(), list(states), fail, fails
        self.sent = []

    def head(self, url, timeout):
        self.image_url = url
        return self.image

    def request(self, method, url, headers, timeout, **kwargs):
        path = url.removeprefix(post.GRAPH + "/")
        if path == self.fail and self.fails:
            self.fails -= 1
            self.failed = getattr(self, "failed", 0) + 1
            return Reply({"error": {"code": 190, "message": "secret-token"}}, 400)
        if method == "POST":
            self.sent.append((path, kwargs["json"]))
            return Reply({"id": "c1"})
        if path == f"{post.ACCOUNT}/stories":
            return Reply({"data": [{"timestamp": t} for t in self.stories]})
        return Reply({"status_code": self.states.pop(0)})


def go(http, now=NOON):
    return post.run("secret-token", now, http, sleep=lambda _: None)


@pytest.mark.parametrize("now,hour", [(NOON, "2026122508"), (EVENING, "2026122517")])
def test_posts_the_current_picture_in_both_slots(now, hour):
    http = Http()
    assert go(http, now) == "posted"
    assert http.image_url.endswith(f"/social/rates-{hour}.jpg")
    assert http.sent == [(f"{post.ACCOUNT}/media", {"media_type": "STORIES", "image_url": http.image_url}),
                         (f"{post.ACCOUNT}/media_publish", {"creation_id": "c1"})]


def test_one_story_per_slot():
    http = Http(stories=["2026-12-25T08:31:00+0000"])
    assert go(http) == "already posted" and http.sent == []


def test_an_earlier_story_does_not_block_the_slot():
    assert go(Http(stories=["2026-12-25T08:29:00+0000"])) == "posted"


@pytest.mark.parametrize("hour,minute", [(8, 29), (9, 30), (12, 0), (16, 59), (18, 0)])
def test_nothing_outside_the_slots(hour, minute):
    http = Http()
    assert go(http, NOON.replace(hour=hour, minute=minute)) == "outside the posting times"
    assert http.sent == []


@pytest.mark.parametrize("image", [Reply(status=404), Reply(kind="text/html")])
def test_no_picture_means_no_story(image):
    http = Http(image=image)
    assert go(http) == "no fresh price picture" and http.sent == []


@pytest.mark.parametrize("states", [("ERROR",) * 2, ("IN_PROGRESS",) * post.POLLS * 2])
def test_unready_picture_is_never_published(states):
    http = Http(states=states)
    with pytest.raises(post.StoryError):
        go(http)
    assert [path for path, _ in http.sent] == [f"{post.ACCOUNT}/media"] * 2


def test_errors_never_show_the_token():
    with pytest.raises(post.StoryError) as e:
        go(Http(fail=f"{post.ACCOUNT}/stories"))
    assert "secret-token" not in str(e.value) and "190" in str(e.value)


@pytest.mark.parametrize("path", [f"{post.ACCOUNT}/stories", f"{post.ACCOUNT}/media", "c1"])
def test_one_failure_before_publishing_is_retried(path):
    http = Http(fail=path, fails=1)
    assert go(http) == "posted"
    assert [p for p, _ in http.sent].count(f"{post.ACCOUNT}/media_publish") == 1


def test_publishing_is_never_repeated():
    http = Http(fail=f"{post.ACCOUNT}/media_publish")
    with pytest.raises(post.StoryError):
        go(http)
    assert http.failed == 1


def test_the_whole_run_has_a_deadline_that_a_retry_cannot_swallow(monkeypatch, capsys):
    class Slow(Http):
        def request(self, method, url, headers, timeout, **kwargs):
            self.tried = getattr(self, "tried", 0) + 1
            time.sleep(5)

    http = Slow()
    monkeypatch.setenv("INSTAGRAM_TOKEN", "secret-token")
    monkeypatch.setattr(post, "DEADLINE_SECONDS", 1)
    monkeypatch.setattr(post.requests, "Session", lambda: http)
    monkeypatch.setattr(post, "slot_start", lambda now: NOON)
    started = time.monotonic()
    assert post.main() == 1
    assert time.monotonic() - started < 3
    assert http.tried == 1 and http.sent == []
    assert "::error::price story: out of time" in capsys.readouterr().out


def test_the_deadline_leaves_room_for_the_alert_step():
    assert post.DEADLINE_SECONDS == 25


def test_one_hung_request_leaves_time_for_the_retry():
    assert post.REQUEST_SECONDS * 2 < post.DEADLINE_SECONDS
