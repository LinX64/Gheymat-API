import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import publish_loop
import verify_sealed
from assemble_site import read_sealed
from gheymat_seal import Sealer
from price_story_post import SITE

REPO = "LinX64/Gheymat-API"
WORKFLOW = "gheymat-latest.yml"
LATEST = "v1/latest"
DAILY = "v1/daily.json"
WAITING = ("queued", "pending", "waiting", "requested")
WAITING_WITHIN = 600
KEYS = ("GHEYMAT_PAYLOAD_KEY", "GHEYMAT_SIGNING_KEY")
UNUSED = (*publish_loop.SNAPSHOT_KEYS, *publish_loop.MESSAGE_SECRETS, *publish_loop.STORE_SECRETS,
          "FCM_SERVICE_ACCOUNT", "ANTHROPIC_API_KEY", "GHEYMAT_SOURCES", "GHEYMAT_STATE_DIR")
REFUSED = 3


class Refused(Exception):
    pass


def check_secrets(environ, deploy: bool) -> None:
    needed = (*KEYS, *publish_loop.CLOUDFLARE_SECRETS) if deploy else KEYS
    missing = [name for name in needed if not environ.get(name)]
    if missing:
        raise Refused("not set: " + ", ".join(missing))


def created_at(run: dict) -> float:
    return datetime.datetime.fromisoformat(run["createdAt"].replace("Z", "+00:00")).timestamp()


def blocks(run: dict, now: float) -> bool:
    if run["status"] in WAITING:
        return now - created_at(run) < WAITING_WITHIN
    return run["status"] != "completed"


def check_runs(loop, allow_unknown: bool) -> None:
    code, output = loop.env.run(
        ["gh", "run", "list", "-R", REPO, "--workflow", WORKFLOW, "--limit", "20", "--json", "status,createdAt"],
        env=loop.child_env(*publish_loop.APP_SECRETS[1:], *publish_loop.CLOUDFLARE_SECRETS),
        timeout=30,
    )
    try:
        if code != 0:
            raise ValueError
        now = loop.env.now()
        active = [run for run in json.loads(output) if blocks(run, now)]
    except (ValueError, KeyError, TypeError, AttributeError):
        if allow_unknown:
            loop.say("::warning::run list unavailable, continuing as asked")
            return
        raise Refused("the list of publish runs is unavailable") from None
    if active:
        raise Refused("a publish run is active")


def restore(loop, state: Path | None) -> None:
    if state is not None:
        if not state.is_dir():
            raise Refused("the saved state is missing")
        shutil.copytree(state, "dist", ignore=shutil.ignore_patterns(".git"))
        return
    code, _ = loop.env.run(
        ["git", "clone", "-q", "--depth", "1", "--single-branch", "--branch", "gh-pages",
         f"https://github.com/{REPO}.git", "dist"],
        env=loop.child_env(*publish_loop.APP_SECRETS, *publish_loop.CLOUDFLARE_SECRETS), timeout=300,
    )
    if code != 0:
        raise Refused("the saved state could not be downloaded")
    loop.env.rmtree("dist/.git")


def fetch_live(get, sealer: Sealer, logical: str):
    name = sealer.opaque_path(logical)
    try:
        reply = get(f"{SITE}/{name}", headers={"Cache-Control": "no-cache"}, timeout=20)
    except Exception:
        raise Refused("the live feed is unavailable") from None
    if reply.status_code == 404:
        return None
    if reply.status_code != 200:
        raise Refused("the live feed is unavailable")
    path = Path("live") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(reply.content)
    found = read_sealed(Path("live"), logical, sealer)
    if found is None:
        raise Refused("a live document cannot be opened")
    return found


def live_issued(get, sealer: Sealer) -> int:
    found = fetch_live(get, sealer, LATEST)
    if found is None:
        raise Refused("the live feed is unavailable")
    return found[1]


def saved_issued(sealer: Sealer) -> int:
    latest = read_sealed(Path("dist"), LATEST, sealer)
    daily = read_sealed(Path("dist"), DAILY, sealer)
    if latest is None or daily is None or not daily[0].get("codes") or not Path("dist/archive").is_dir():
        raise Refused("the saved state is missing")
    return latest[1]


def copy_newer(get, sealer: Sealer, logical: str) -> bool:
    live = fetch_live(get, sealer, logical)
    if live is None:
        return False
    saved = read_sealed(Path("dist"), logical, sealer)
    if saved is not None and saved[1] >= live[1]:
        return False
    name = sealer.opaque_path(logical)
    shutil.copyfile(Path("live") / name, Path("dist") / name)
    return True


def catch_up(get, sealer: Sealer) -> int:
    logicals = ["health"] + [f"v1/{rel}" for rel in verify_sealed.relative_logicals(["core", "ai"], verify_sealed.all_codes())]
    with ThreadPoolExecutor(max_workers=8) as pool:
        return sum(pool.map(lambda logical: copy_newer(get, sealer, logical), logicals))


def check_age(get, sealer: Sealer, saved: int) -> None:
    if saved < live_issued(get, sealer):
        raise Refused("the saved state is older than the live feed")


def build_site(loop) -> tuple[int, list[str]]:
    began = loop.env.now()
    loop.have_dist = True
    if loop.build() != 0:
        raise Refused("the build failed")
    ready, log = loop.assemble_site()
    if not ready:
        raise Refused("the site check failed")
    return loop.env.now() - began, log


def publish(loop, args, get, sealer: Sealer) -> int:
    check_runs(loop, args.allow_unknown_runs)
    restore(loop, args.state)
    saved_issued(sealer)
    loop.say(f"backup: {catch_up(get, sealer)} documents brought up to date")
    saved = saved_issued(sealer)
    check_age(get, sealer, saved)
    began = loop.env.now()
    build_seconds, log = build_site(loop)
    if not args.deploy:
        loop.say("backup: dry run finished, nothing was deployed")
        return 0
    loop.env.remove(f"{publish_loop.WRANGLER_DIR}/node_modules/.installed")
    loop.setup_cloudflare()
    if not loop.mirror:
        raise Refused("the deploy tool is unavailable")
    check_runs(loop, args.allow_unknown_runs)
    check_age(get, sealer, saved)
    return 0 if loop.deploy_cloudflare(began, build_seconds, True, log) else 1


def parse(argv) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Build the feed once from another machine. Nothing is deployed without --deploy.")
    ap.add_argument("--deploy", action="store_true", help="deploy the result")
    ap.add_argument("--state", type=lambda text: Path(text).resolve(), default=None,
                    help="folder with a saved copy of the feed; default is the published copy")
    ap.add_argument("--allow-unknown-runs", action="store_true",
                    help="continue when the list of publish runs cannot be read; an active run still stops it")
    return ap.parse_args(argv)


def make_loop(env) -> publish_loop.Loop:
    environ = {name: value for name, value in os.environ.items() if name not in UNUSED}
    environ.update(GHEYMAT_PLAIN="0", GHEYMAT_LIVE_STATE="live-guard.json", FLOOR_SECONDS="90")
    loop = publish_loop.Loop(env, environ, None, python=sys.executable)
    loop.iteration = 1
    loop.apply_knobs()
    return loop


def main(argv=None, env=None, get=None) -> int:
    args = parse(argv)
    if get is None:
        import requests
        get = requests.Session().get
    home = Path.cwd()
    work = tempfile.mkdtemp(prefix="feed-backup-")
    try:
        check_secrets(os.environ, args.deploy)
        os.chdir(work)
        Path("tools").symlink_to(Path(__file__).resolve().parent)
        return publish(make_loop(env or publish_loop.Env()), args, get, Sealer.from_env())
    except Refused as reason:
        print(f"backup: refused, {reason}", file=sys.stderr)
        return REFUSED
    finally:
        os.chdir(home)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
