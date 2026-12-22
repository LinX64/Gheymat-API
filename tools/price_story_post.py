import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

GRAPH = "https://graph.facebook.com/v27.0"
ACCOUNT = "17841465471631528"
SITE = "https://gheymat-feed.pages.dev"
TEHRAN = timezone(timedelta(hours=3, minutes=30))
SLOTS = ((12, 0), (20, 30))
SLOT_LENGTH = timedelta(hours=1)
POLLS = 6
POLL_SECONDS = 5
DEADLINE_SECONDS = 25
REQUEST_SECONDS = 8


class StoryError(Exception):
    pass


class Deadline(Exception):
    pass


def out_of_time(*_):
    raise Deadline("out of time")


def slot_start(now):
    local = now.astimezone(TEHRAN)
    for hour, minute in SLOTS:
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start <= local < start + SLOT_LENGTH:
            return start
    return None


def call(http, method, path, token, **kwargs):
    try:
        response = http.request(method, f"{GRAPH}/{path}", headers={"Authorization": f"Bearer {token}"},
                                timeout=REQUEST_SECONDS, **kwargs)
        body = response.json()
    except (requests.RequestException, ValueError) as e:
        raise StoryError(f"{path}: {type(e).__name__}") from None
    if response.status_code != 200:
        error = body.get("error") if isinstance(body, dict) else None
        raise StoryError(f"{path}: HTTP {response.status_code}, code {(error or {}).get('code')}")
    return body


def posted_since(stories, start):
    return any(datetime.strptime(s["timestamp"], "%Y-%m-%dT%H:%M:%S%z") >= start for s in stories)


def ready_container(token, image, http, sleep):
    container = call(http, "POST", f"{ACCOUNT}/media", token, json={"media_type": "STORIES", "image_url": image})["id"]
    for _ in range(POLLS):
        status = call(http, "GET", container, token, params={"fields": "status_code"}).get("status_code")
        if status == "FINISHED":
            return container
        if status != "IN_PROGRESS":
            raise StoryError(f"picture was not accepted: {status}")
        sleep(POLL_SECONDS)
    raise StoryError("picture was not ready in time")


def retried(step, sleep):
    try:
        return step()
    except StoryError:
        sleep(POLL_SECONDS)
        return step()


def run(token, now, http, sleep=time.sleep):
    start = slot_start(now)
    if start is None:
        return "outside the posting times"
    image = f"{SITE}/social/rates-{now:%Y%m%d%H}.jpg"
    found = http.head(image, timeout=REQUEST_SECONDS)
    if found.status_code != 200 or not found.headers.get("Content-Type", "").startswith("image/jpeg"):
        return "no fresh price picture"
    stories = retried(lambda: call(http, "GET", f"{ACCOUNT}/stories", token, params={"fields": "timestamp"}), sleep)
    if posted_since(stories.get("data", []), start):
        return "already posted"
    container = retried(lambda: ready_container(token, image, http, sleep), sleep)
    call(http, "POST", f"{ACCOUNT}/media_publish", token, json={"creation_id": container})
    return "posted"


def main():
    token = os.environ.get("INSTAGRAM_TOKEN", "")
    if not token:
        print("price story: INSTAGRAM_TOKEN is not set")
        return 0
    signal.signal(signal.SIGALRM, out_of_time)
    signal.alarm(DEADLINE_SECONDS)
    try:
        print("price story: " + run(token, datetime.now(timezone.utc), requests.Session()))
    except (Deadline, StoryError, requests.RequestException) as e:
        print(f"::error::price story: {type(e).__name__ if isinstance(e, requests.RequestException) else e}")
        return 1
    finally:
        signal.alarm(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
