import contextlib
import datetime
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import cadence
import deploy_times
import fcm_hint
import live_notify
import run_report
import split_checks
from times import STAMP
from values import is_number

HINT_MIN_SECONDS = 20
TOOLS_DIR = Path(__file__).resolve().parent
SNAPSHOT = "tools/gheymat_snapshot.py"
VERIFY = "tools/verify_sealed.py"
ASSEMBLE = "tools/assemble_site.py"
WRANGLER_DIR = "tools/wrangler"
WRANGLER = f"{WRANGLER_DIR}/node_modules/.bin/wrangler"
CLOUDFLARE_PROJECT = "gheymat-feed"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
LIVE_FIRST_FROM_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
DIGITS = re.compile(r"[0-9]+")
KEPT_IN_DIST = ("v1", "d", "archive")
POLL_SECONDS = 15
GITHUB_PUSH_SPACING = 400
SLOW_LANE_SPACING = 1800
SLOW_LANE_BACKOFF = 600
SLOW_LANE_ALARM = 5400
STATE_FILE = "loop-state.json"
STATE_MAX_AGE = 200
CHAIN_RESERVE = 35
ITERATION_MIN = 60
INSTALL_CAP = 60
TOOL_CHECK_CAP = 30
FLUSH_MIN = 20
NEWS_DEPLOY_MIN = 20
NEWS_MIN_SECONDS = 40
SLOW_MIN_SECONDS = 125
DEPLOY_CAP = 90
NOTIFY_CAP = 30
STAMP_FIELDS = ("last_publish", "last_gh", "last_slow", "slow_ok_at")
STATE_FIELDS = (
    "last_mark",
    "last_publish",
    "last_gh",
    "last_slow",
    "slow_ok_at",
    "slow_after",
    "failures",
    "cf_failures",
    "gh_failures",
    "store_failures",
    "nothing",
    "iteration",
    "fast_ok",
    "fast_retry",
    "grace",
    "force",
    "force_slow",
    "hot_until",
    "slow_alarm",
    "pages_tried",
    "want_fetch",
    "have_dist",
    "fresh_restore",
    "slow_pending",
    "news_unsaved",
)
ALERT_PAGES = "Feed: Cloudflare deploy failing"
ALERT_STORE = "Feed: store failing"
ALERT_SLOW = "Feed: slow lane stalled"
ALERT_BUILD = "Feed: build or GitHub publish failing"
STORE_SECRETS = ("FEED_STORE_KEY_ID", "FEED_STORE_SECRET", "FEED_STORE_BUCKET")
NEWS_LOG_PREFIXES = ("news:", "::warning::news:", "ai: news", "document ")
NOTIFY_LOG_PREFIXES = ("live-notify:", "telegram-rates:")
KIND_PATTERN = re.compile(r"[a-z]{1,16}")
CLOUDFLARE_SECRETS = ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID")
MESSAGE_SECRETS = ("LIVE_NOTIFY_SECRET", "TELEGRAM_BOT_TOKEN")
SEAL_SECRETS = ("GHEYMAT_PAYLOAD_KEY", "GHEYMAT_SIGNING_KEY")
BUILD_SECRETS = (*SEAL_SECRETS, "GHEYMAT_STATE_KEY", "MARKET_CAPS_KEY")
NEWS_SECRETS = (*SEAL_SECRETS, "GHEYMAT_STATE_KEY", "ANTHROPIC_API_KEY", "GHEYMAT_AI_SOURCES",
                "GHEYMAT_AI_SOURCES_EXTRA", "GHEYMAT_AI_SOURCES_MORE")
SLOW_SECRETS = (*NEWS_SECRETS, "MARKET_CAPS_KEY", "ENERGY_DATA_KEY")
SECRETS = {"GH_TOKEN", "FCM_SERVICE_ACCOUNT", *SLOW_SECRETS, *MESSAGE_SECRETS, *CLOUDFLARE_SECRETS, *STORE_SECRETS}


class Env:
    def now(self):
        return int(time.time())

    def sleep(self, seconds):
        time.sleep(seconds)

    def rand(self, low, high):
        return random.randint(low, high)

    def emit(self, line):
        print(line, flush=True)

    def emit_err(self, line):
        print(line, file=sys.stderr, flush=True)

    def run(self, argv, env=None, timeout=None, cwd=None):
        try:
            process = subprocess.Popen(
                argv,
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except OSError:
            return 127, ""
        try:
            output, _ = process.communicate(timeout=timeout)
            return process.returncode, output or ""
        except subprocess.TimeoutExpired:
            return 124, self.stop_group(process)

    def stop_group(self, process):
        for signal_number in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, signal_number)
            except OSError:
                return ""
            try:
                output, _ = process.communicate(timeout=10)
                return output or ""
            except subprocess.TimeoutExpired:
                continue
        return ""

    def rmtree(self, path):
        shutil.rmtree(path, ignore_errors=True)

    def mkdir(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)

    def move(self, source, target):
        shutil.move(source, target)

    def touch(self, path):
        Path(path).touch()

    def exists(self, path):
        return Path(path).exists()

    def remove(self, path):
        with contextlib.suppress(OSError):
            Path(path).unlink()

    def clear_top(self, path, keep):
        for entry in Path(path).iterdir():
            if entry.name in keep:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink()

    def read_text(self, path):
        return Path(path).read_text()

    def write_text(self, path, text):
        target = Path(path)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(text)
        os.replace(temp, target)

    def append_text(self, path, text):
        with Path(path).open("a", encoding="utf-8") as handle:
            handle.write(text)


def make_poll(failures):
    state = {}

    def poll():
        try:
            if "snap" not in state:
                sys.path.insert(0, str(TOOLS_DIR))
                import gheymat_snapshot
                import requests

                state["snap"] = gheymat_snapshot
                state["session"] = requests.Session()
            snap = state["snap"]
            mark = snap.hansha_mark(snap.fetch_hansha(state["session"]))
            return mark if isinstance(mark, str) else ""
        except Exception as error:
            failures.append(type(error).__name__)
            return ""

    return poll


def build_sync(environ, log, include_v2):
    sys.path.insert(0, str(TOOLS_DIR))
    import feed_sync
    import r2_store
    import verify_sealed
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from gheymat_seal import DEFAULT_KID, KEY_LEN, unb64

    payload_key = unb64(environ["GHEYMAT_PAYLOAD_KEY"])
    if len(payload_key) != KEY_LEN:
        raise ValueError("bad key length")
    public_keys = {DEFAULT_KID: Ed25519PublicKey.from_public_bytes(unb64(verify_sealed.PUBLIC_KEY_B64))}
    store = r2_store.R2Store(
        environ["CLOUDFLARE_ACCOUNT_ID"],
        environ["FEED_STORE_BUCKET"],
        environ["FEED_STORE_KEY_ID"],
        environ["FEED_STORE_SECRET"],
    )
    return feed_sync.FeedSync(
        store, payload_key, public_keys, clock=time.time, log=log, workers=8, include_v2=include_v2
    )


def is_recent(saved_at, now) -> bool:
    if not is_number(saved_at):
        return False
    return 0 <= now - saved_at <= STATE_MAX_AGE


class Loop:
    iteration = 0
    failures = 0
    cf_failures = 0
    gh_failures = 0
    nothing = 0
    red = False
    last_mark = ""
    hot_until = 0
    tiers = False
    hours = False
    tier_logged = ""
    last_publish = 0
    last_gh = 0
    seeded = False
    have_dist = False
    want_fetch = True
    clean = False
    fast_retry = True
    grace = False
    force = False
    fast_ok = True
    date_warned = False
    cadence = 180
    last_slow = 0
    slow_after = 0
    slow_ok_at = 0
    slow_alarm = False
    fresh_restore = True
    force_slow = False
    slow_pending = False
    news_unsaved = False
    floor_seconds = 90
    order = "default"
    started = 0
    sync = None
    configured = False
    store_mode = "off"
    pages_mode = "every"
    include_v2 = True
    store_failures = 0
    pages_tried = False
    hard = None
    push_timed_out = False
    save_warned = False
    site_seconds = 0
    live_after = 0
    counts = (None, None)
    summary_started = False

    def __init__(self, env, environ, poll, python="python", mirror=False, sync_factory=None):
        self.env = env
        self.environ = environ
        self.poll = poll
        self.python = python
        self.mirror = mirror
        self.alerted = set()
        self.output = ""
        self.split = None
        self.sync_factory = sync_factory or build_sync

    def bounded(self, timeout):
        if self.hard is None:
            return timeout
        left = max(1, self.usable_end() - self.env.now())
        return left if timeout is None else min(timeout, left)

    def usable_end(self):
        return self.hard - CHAIN_RESERVE

    def set_hard(self):
        hard = self.environ.get("PUBLISH_HARD_SECONDS", "")
        if self.hard is None and DIGITS.fullmatch(hard):
            self.hard = (self.started or self.env.now()) + int(hard)

    def time_left(self):
        return None if self.hard is None else self.usable_end() - self.env.now()

    def capped(self, timeout):
        if self.hard is None:
            return timeout
        return self.bounded(min(timeout, INSTALL_CAP))

    def mask(self, line):
        values = [self.environ.get(name) for name in ("GH_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "FCM_SERVICE_ACCOUNT", *STORE_SECRETS)]
        values.append(self.fcm_private_key())
        for value in values:
            if value:
                line = line.replace(value, "***")
        return line

    def fcm_private_key(self):
        try:
            key = json.loads(self.environ.get("FCM_SERVICE_ACCOUNT", "")).get("private_key")
        except (ValueError, AttributeError):
            return None
        return key if isinstance(key, str) else None

    def say(self, line):
        self.env.emit(self.mask(line))

    def say_err(self, line):
        self.env.emit_err(self.mask(line))

    @contextlib.contextmanager
    def group(self, title):
        self.say(f"::group::{title}")
        try:
            yield
        finally:
            self.say("::endgroup::")

    def report(self, now, code, reached, pages):
        rates, changed = self.counts
        self.say(run_report.headline(self.iteration, code, reached, self.live_after, rates, changed, pages))
        path = self.environ.get("GITHUB_STEP_SUMMARY", "")
        if not path:
            return
        row = run_report.summary_row(
            self.iteration, self.clock(now), code, reached, self.live_after, rates, changed, pages)
        with contextlib.suppress(OSError):
            self.env.append_text(path, row if self.summary_started else run_report.SUMMARY_HEAD + row)
            self.summary_started = True

    def choice(self, name, options, default):
        value = self.environ.get(name, "")
        if not value:
            return default
        if value in options:
            return value
        self.say(f"::warning::{name} has an unknown value, using {default}")
        return default

    def configure(self):
        if self.configured:
            return
        self.configured = True
        self.store_mode = self.choice("GHEYMAT_STORE", ("off", "shadow", "on"), "off")
        self.pages_mode = self.choice("GHEYMAT_PAGES", ("every", "shell", "off"), "every")
        self.include_v2 = self.choice("FEED_STORE_V2", ("1", "0"), "1") == "1"
        self.tiers = self.choice("GHEYMAT_CADENCE_TIERS", ("on", "off"), "off") == "on"
        self.hours = self.choice("GHEYMAT_HOURS", ("on", "off"), "off") == "on"
        if self.store_mode != "off":
            needed = (*STORE_SECRETS, "CLOUDFLARE_ACCOUNT_ID")
            if not all(self.environ.get(name) for name in needed):
                self.say("::warning::feed store is off: repository secrets are missing")
                self.store_mode = "off"

    def store_active(self):
        return self.store_mode in ("shadow", "on")

    def app_channel(self):
        return (self.mirror and self.pages_mode == "every") or self.store_mode == "on"

    def alert(self, title, detail):
        if title in self.alerted:
            return
        env = self.child_env("GH_TOKEN")
        repo = self.environ.get("GITHUB_REPOSITORY", "")
        if repo:
            env["GH_REPO"] = repo
        code, output = self.env.run(
            ["gh", "issue", "list", "--state", "open", "--search", f'"{title}" in:title', "--json", "title", "--jq", ".[].title"],
            env=env,
            timeout=self.bounded(30),
        )
        if code == 0 and title in output.splitlines():
            self.alerted.add(title)
            return
        owner = self.environ.get("GITHUB_REPOSITORY_OWNER", "")
        body = f"{detail} @{owner}" if owner else detail
        code, _ = self.env.run(["gh", "issue", "create", "--title", title, "--body", body], env=env, timeout=self.bounded(30))
        if code == 0:
            self.alerted.add(title)
        else:
            self.say(f"::warning::The alert issue could not be opened (code {code})")

    def child_env(self, *secrets, **extra):
        child = {name: value for name, value in self.environ.items() if name in secrets or name not in SECRETS}
        child["PYTHONUNBUFFERED"] = "1"
        child.update(extra)
        return child

    def run_visible(self, argv, *secrets, timeout=None):
        code, output = self.env.run(argv, env=self.child_env(*secrets), timeout=self.bounded(timeout))
        self.output = output
        for line in output.splitlines():
            self.say(line)
        return code

    def clock(self, moment):
        return time.strftime("%H:%M:%SZ", time.gmtime(moment))

    def start(self):
        self.started = self.env.now()
        self.set_hard()
        self.configure()
        payload = self.environ.get("GHEYMAT_PAYLOAD_KEY", "")
        signing = self.environ.get("GHEYMAT_SIGNING_KEY", "")
        if not payload or not signing:
            self.say_err("GHEYMAT_PAYLOAD_KEY / GHEYMAT_SIGNING_KEY secrets are not set")
            return False
        state_key = (self.environ.get("GHEYMAT_STATE_KEY") or "").strip()
        if state_key:
            import headline_log
            if not headline_log.state_keys({"GHEYMAT_STATE_KEY": state_key}):
                self.say("::warning::GHEYMAT_STATE_KEY is invalid")
        else:
            self.say("::warning::GHEYMAT_STATE_KEY is not set")
        self.setup_cloudflare()
        return True

    def tool_works(self):
        code, _ = self.env.run(
            [WRANGLER, "--version"],
            env=self.child_env(WRANGLER_SEND_METRICS="false"),
            timeout=self.bounded(TOOL_CHECK_CAP),
        )
        return code == 0

    def setup_cloudflare(self):
        if self.pages_mode == "off":
            self.mirror = False
            return
        if not self.environ.get("CLOUDFLARE_API_TOKEN") or not self.environ.get("CLOUDFLARE_ACCOUNT_ID"):
            self.mirror = False
            self.say("::warning::Cloudflare deploy is off: repository secrets are missing")
            return
        install = ["npm", "ci", "--prefer-offline", "--ignore-scripts", "--loglevel=error", "--prefix", WRANGLER_DIR]
        installed = False
        tried = 0
        for attempt in (1, 2, 3):
            tried = attempt
            code, _ = self.env.run(
                install,
                env=self.child_env(),
                timeout=self.capped(300),
            )
            if code == 0 and self.tool_works():
                installed = True
                break
            if attempt < 3:
                left = self.time_left()
                if left is not None and left < INSTALL_CAP + attempt * 10 + ITERATION_MIN + 30:
                    break
                self.env.sleep(attempt * 10)
        if not installed:
            self.mirror = False
            self.say(f"::error::Cloudflare deploy is off: Wrangler install failed{' 3 times' if tried == 3 else ''}")
            return
        self.mirror = True

    def apply_knobs(self):
        self.configure()
        floor = self.environ.get("FLOOR_SECONDS", "")
        if DIGITS.fullmatch(floor):
            self.floor_seconds = int(floor)
        else:
            self.say("::warning::FLOOR_SECONDS is not a number, using 90")
            self.floor_seconds = 90
        self.floor_seconds = max(90, min(900, self.floor_seconds))
        order = self.environ.get("GHEYMAT_ORDER", "default")
        if order not in ("default", "live-first", "primary-only"):
            self.say("::warning::unknown order, using default")
            order = "default"
        self.order = order
        self.environ["GHEYMAT_ORDER"] = order
        self.environ.setdefault("GHEYMAT_LIVE_FIRST_FROM", "")
        self.environ.setdefault("GHEYMAT_LIVE_STATE", "")

    def live_first_start(self):
        text = self.environ.get("GHEYMAT_LIVE_FIRST_FROM", "")
        if not LIVE_FIRST_FROM_PATTERN.fullmatch(text):
            if not self.date_warned:
                self.say("::warning::GHEYMAT_LIVE_FIRST_FROM is not YYYY-MM-DDTHH:MM:SSZ, ignored")
                self.date_warned = True
            return 0
        try:
            moment = datetime.datetime.strptime(text, STAMP)
        except ValueError:
            return 0
        return int(moment.replace(tzinfo=datetime.UTC).timestamp())

    def is_live_first(self, now):
        if self.order == "live-first":
            return True
        if self.order == "default" and self.environ.get("GHEYMAT_LIVE_FIRST_FROM", ""):
            start = self.live_first_start()
            return start > 0 and now >= start
        return False

    def quiet_until(self):
        try:
            value = json.loads(self.env.read_text(self.environ["GHEYMAT_LIVE_STATE"])).get("quiet_until")
            if not is_number(value):
                return 0
            return max(0, int(value // 1))
        except Exception:
            return 0

    def is_due(self, now, since, mark):
        live_first = self.is_live_first(now)
        self.cadence = 180
        if live_first and now >= self.quiet_until() and self.fast_ok:
            self.cadence = self.floor_seconds + self.env.rand(-15, 15)
        name = cadence.PEAK
        if self.tiers:
            name = cadence.PEAK if now < self.hot_until else cadence.tier(now)
            self.cadence = max(self.cadence, cadence.tier_seconds(name, self.cadence))
            if name != self.tier_logged:
                self.tier_logged = name
                self.say(f"Cadence: {name}")
        due = False
        moved = False
        if since >= self.cadence or (self.force and since >= 45):
            due = True
        elif since >= 45 and mark and mark != self.last_mark:
            due = True
            moved = True
        if due and not self.app_channel() and now - self.last_gh < GITHUB_PUSH_SPACING:
            due = False
        if due and moved and self.tiers and name != cadence.PEAK:
            self.hot_until = now + cadence.HOT_SECONDS
        return due

    def poll_gap(self, now, deadline, since=None):
        poll = POLL_SECONDS
        if self.tiers and now >= self.hot_until:
            poll = cadence.poll_seconds(cadence.tier(now))
        if self.tiers and since is not None and since < self.cadence:
            poll = min(poll, max(1, self.cadence - since))
        return min(poll, max(1, deadline - now))

    def push_pages(self, message):
        self.push_timed_out = False
        identity = ["-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}"]
        token = self.environ.get("GH_TOKEN", "")
        repository = self.environ.get("GITHUB_REPOSITORY", "")
        url = f"https://x-access-token:{token}@github.com/{repository}.git"
        steps = (
            (["git", "init", "-q"], None),
            (["git", "checkout", "-q", "-b", "gh-pages"], None),
            (["git", *identity, "add", "-A"], None),
            (["git", *identity, "commit", "-q", "-m", message], None),
            (["git", "push", "-q", "-f", url, "gh-pages"], 120),
        )
        for argv, timeout in steps:
            code, _ = self.env.run(argv, env=self.child_env(), timeout=self.bounded(timeout), cwd="dist")
            if code == 124 and argv[1] == "push":
                self.push_timed_out = True
            if code != 0:
                return False
        return True

    def restore(self):
        self.env.rmtree("restore")
        self.env.mkdir("restore")
        env = self.child_env()
        code, _ = self.env.run(["git", "fetch", "-q", "--depth", "1", "origin", "gh-pages"], env=env, timeout=self.bounded(120))
        if code == 0:
            code, _ = self.env.run(["git", "--work-tree=restore", "checkout", "-q", "FETCH_HEAD", "--", "."], env=env, timeout=self.bounded(None))
        if code == 0:
            self.env.run(["git", "reset", "-q"], env=env, timeout=self.bounded(None))
            self.env.rmtree("dist")
            self.env.move("restore", "dist")
            self.have_dist = True
            self.fresh_restore = True
            self.want_fetch = False
            self.news_unsaved = False
            if not self.seeded:
                code, output = self.env.run(["git", "log", "-1", "--format=%ct", "FETCH_HEAD"], env=env, timeout=self.bounded(None))
                text = output.strip()
                self.last_gh = int(text) if code == 0 and DIGITS.fullmatch(text) else 0
                self.seeded = True
        else:
            self.env.run(["git", "reset", "-q"], env=env, timeout=self.bounded(None))
        self.env.rmtree("restore")

    def snapshot_argv(self, *arguments):
        return [self.python, SNAPSHOT, "--out", "dist", *arguments]

    def verify_dist(self):
        return 0 if self.run_visible([self.python, VERIFY, "dist"], "GHEYMAT_PAYLOAD_KEY") == 0 else 90

    def build(self):
        self.split = None
        self.counts = (None, None)
        if not self.have_dist:
            return 91
        self.env.clear_top("dist", KEPT_IN_DIST)
        self.env.touch("dist/.nojekyll")
        code = self.run_visible(self.snapshot_argv("--split-check"), *BUILD_SECRETS)
        self.split = split_checks.found(self.output)
        self.counts = run_report.counts(self.output)
        if code == 0:
            code = self.verify_dist()
        return code

    def run_slow_lane(self, now):
        left = self.time_left()
        due = now >= self.slow_after and (
            self.fresh_restore or self.force_slow or now - self.last_slow >= SLOW_LANE_SPACING
        )
        if not due or (left is not None and left < SLOW_MIN_SECONDS):
            return False
        backfill = self.environ.get("BACKFILL") or "12"
        code = self.run_visible(
            self.snapshot_argv("--history", "--ai", "--defer-news", "--backfill", backfill, "--pace", "3"),
            *SLOW_SECRETS,
            timeout=None if left is None else max(1, left - ITERATION_MIN),
        )
        if code != 0:
            self.say(f"::warning::#{self.iteration} slow lane failed (code {code})")
            self.slow_after = now + SLOW_LANE_BACKOFF
        if self.verify_dist() != 0:
            self.clean = False
            self.have_dist = False
            self.want_fetch = True
            return False
        if code == 0:
            self.last_slow = now
            self.slow_ok_at = now
            self.slow_alarm = False
            self.alerted.discard(ALERT_SLOW)
            self.fresh_restore = False
            self.force_slow = False
            self.slow_pending = True
        return code == 0

    def assemble_site(self):
        began = self.env.now()
        log = []
        self.env.rmtree("site")
        steps = (
            ([self.python, ASSEMBLE, "--src", "dist", "--out", "site"], self.child_env(*SEAL_SECRETS)),
            ([self.python, VERIFY, "--site", "site"], self.child_env("GHEYMAT_PAYLOAD_KEY")),
        )
        for argv, env in steps:
            code, output = self.env.run(argv, env=env, timeout=self.bounded(None))
            log.extend(output.splitlines())
            if code != 0:
                return False, log
        self.site_seconds = self.env.now() - began
        return True, log

    def update_state_file(self, name, updated, warning):
        directory = self.environ.get("GHEYMAT_STATE_DIR", "")
        if not directory:
            return
        path = f"{directory}/{name}"
        try:
            try:
                text = self.env.read_text(path)
            except (OSError, ValueError):
                text = ""
            self.env.mkdir(directory)
            self.env.write_text(path, updated(text))
        except Exception:
            self.say(f"::warning::{warning} could not be saved")

    def record_deploy(self):
        self.update_state_file(
            deploy_times.FILE_NAME, lambda text: deploy_times.added(text, self.env.now()), "Deploy time")

    def record_publish(self, now):
        if self.split is None or not cadence.in_day_window(now):
            return
        self.update_state_file(
            split_checks.FILE_NAME, lambda text: split_checks.added(text, now, *self.split), "Agreement count")

    def deploy_cloudflare(self, now, build_seconds, ready, log):
        deployed = ready
        if ready:
            code, output = self.env.run(
                [WRANGLER, "pages", "deploy", "site", "--project-name", CLOUDFLARE_PROJECT, "--branch", "master"],
                env=self.child_env(*CLOUDFLARE_SECRETS, WRANGLER_SEND_METRICS="false"),
                timeout=self.bounded(DEPLOY_CAP),
            )
            log.extend(output.splitlines())
            deployed = code == 0
        if deployed:
            self.record_deploy()
            self.cf_failures = 0
            self.say(
                f"#{self.iteration} cloudflare {self.clock(self.env.now())} "
                f"(build {build_seconds}s, site {self.site_seconds}s, live {self.env.now() - now}s after detection)"
            )
        else:
            self.cf_failures += 1
            self.say(f"::warning::#{self.iteration} Cloudflare deploy failed ({self.cf_failures} in a row)")
            for line in log[-8:]:
                self.say("| " + line.replace("##[", "## ["))
        return deployed

    def get_sync(self):
        if self.sync is None:
            try:
                self.sync = self.sync_factory(environ=self.environ, log=self.say, include_v2=self.include_v2)
            except Exception as error:
                self.sync = None
                kind = getattr(error, "kind", None)
                kind = kind if kind in ("config", "connection") else "unknown"
                self.say(f"::warning::#{self.iteration} feed store setup failed ({kind})")
        return self.sync

    def sync_store(self, now, slow, ready):
        result = None
        if ready:
            sync = self.get_sync()
            if sync is not None:
                try:
                    result = sync.sync(Path("site"), slow)
                except Exception:
                    result = None
        stored = bool(result is not None and getattr(result, "hot_ok", False))
        kinds = getattr(result, "keys_failed_kinds", None)
        if isinstance(kinds, dict) and kinds:
            parts = [
                f"{kind} {count}"
                for kind, count in sorted(kinds.items(), key=lambda item: str(item[0]))
                if isinstance(kind, str) and KIND_PATTERN.fullmatch(kind) and isinstance(count, int)
            ]
            if parts:
                self.say(f"#{self.iteration} feed store failed keys: " + ", ".join(parts))
        if stored:
            self.say(f"#{self.iteration} store ok (live {self.env.now() - now}s after detection)")
        else:
            self.say(f"::warning::#{self.iteration} feed store hot documents not stored")
        return stored

    def publish_github(self, now):
        if now - self.last_gh < GITHUB_PUSH_SPACING:
            self.say(f"#{self.iteration} github push skipped (throttle)")
            return "skipped"
        if self.push_pages(f"Publish {self.iteration}"):
            self.failures = 0
            self.gh_failures = 0
            self.alerted.discard(ALERT_BUILD)
            self.last_gh = now
            self.news_unsaved = False
            self.say(f"#{self.iteration} published {self.clock(self.env.now())}")
            return "ok"
        self.failures += 1
        self.gh_failures += 1
        if not self.push_timed_out:
            self.last_gh = 0
        if self.gh_failures == 2:
            self.want_fetch = True
        self.say_err(f"#{self.iteration} GitHub push failed ({self.failures} in a row)")
        return "failed"

    def send_hint(self):
        left = self.time_left()
        if left is not None and left < HINT_MIN_SECONDS:
            self.say("fcm-hint: skipped")
            return
        fcm_hint.run(self.environ, "dist", self.environ.get("GHEYMAT_STATE_DIR", ""), log=self.say, now=self.env.now())

    def send_alerts(self, read_at):
        left = self.time_left()
        if left is not None and left < HINT_MIN_SECONDS:
            return
        live_notify.run_alerts(self.environ, "dist", read_at, log=self.say)

    def notify(self):
        if not any(self.environ.get(name) for name in MESSAGE_SECRETS):
            return
        left = self.time_left()
        if left is not None and left < HINT_MIN_SECONDS:
            self.say("notify: skipped")
            return
        code, output = self.env.run(
            self.snapshot_argv("--notify"),
            env=self.child_env("GHEYMAT_PAYLOAD_KEY", *MESSAGE_SECRETS),
            timeout=self.bounded(NOTIFY_CAP),
        )
        if code != 0:
            self.say(f"::warning::#{self.iteration} message step exit {code}")
        for line in output.splitlines():
            if line.startswith(NOTIFY_LOG_PREFIXES):
                self.say(line)

    def refresh_news(self):
        left = self.time_left()
        if left is not None and left < NEWS_MIN_SECONDS:
            return
        limit = self.bounded(150)
        code, output = self.env.run(
            self.snapshot_argv("--news-only"),
            env=self.child_env(*NEWS_SECRETS, GHEYMAT_NEWS_SECONDS=str(limit)),
            timeout=limit,
        )
        if code != 0:
            self.say(f"::warning::#{self.iteration} news step exit {code}")
            self.news_unsaved = True
        for line in output.splitlines():
            if line.startswith(NEWS_LOG_PREFIXES):
                self.say(line)
        if "news: refreshed" in output.splitlines():
            self.force = True
            self.force_slow = True
            self.news_unsaved = True
            self.say(f"#{self.iteration} news refreshed")

    def publish_channels(self, now, build_seconds):
        cf_ok = False
        store_ok = False
        self.send_alerts(now)
        pages_wanted = self.pages_mode == "every" or (self.pages_mode == "shell" and not self.pages_tried)
        if pages_wanted:
            self.pages_tried = True
        pages_run = pages_wanted and self.mirror
        ready = False
        log = []
        if pages_run or self.store_active():
            ready, log = self.assemble_site()
        if pages_run:
            cf_ok = self.deploy_cloudflare(now, build_seconds, ready, log)
        elif (
            pages_wanted
            and self.environ.get("CLOUDFLARE_API_TOKEN")
            and self.environ.get("CLOUDFLARE_ACCOUNT_ID")
        ):
            self.cf_failures += 1
            self.say(f"::warning::#{self.iteration} Cloudflare deploy unavailable ({self.cf_failures} in a row)")
        if self.store_active():
            store_ok = self.sync_store(now, self.slow_pending, ready)
            if store_ok:
                self.slow_pending = False
            if self.store_mode == "on":
                self.store_failures = 0 if store_ok else self.store_failures + 1
        self.live_after = self.env.now() - now
        if pages_run or self.store_active():
            self.env.rmtree("site")
        outcome = self.publish_github(now)
        self.env.rmtree("dist/.git")
        return cf_ok, store_ok and self.store_mode == "on", outcome

    def note_build_failure(self, code):
        self.failures += 1
        if code != 2:
            self.have_dist = False
            self.want_fetch = True
        self.say_err(f"#{self.iteration} failed (code {code}, {self.failures} in a row)")

    def app_updated(self, cf_ok, store_ok, gh_ok):
        if self.store_mode == "on":
            return store_ok
        if self.mirror and self.pages_mode == "every":
            return cf_ok
        return gh_ok

    def plan_retry(self, app_published, published, failures_before, nothing_before):
        if app_published:
            self.fast_retry = True
            self.grace = False
            return
        if self.grace and not published:
            self.failures = failures_before
            self.nothing = nothing_before
        if self.fast_retry:
            self.force = True
            self.fast_retry = False
            self.grace = True
        else:
            self.grace = False

    def raise_alarms(self):
        if not self.slow_alarm and self.env.now() - self.slow_ok_at > SLOW_LANE_ALARM:
            self.say("::error::The slow lane has not succeeded for 90 minutes")
            self.red = True
            self.slow_alarm = True
            self.alert(ALERT_SLOW, "Prices publish, but the slow lane (history, forecasts and news) has not succeeded for 90 minutes.")
        if self.cf_failures == 0:
            self.alerted.discard(ALERT_PAGES)
        if self.store_failures == 0:
            self.alerted.discard(ALERT_STORE)
        if self.cf_failures == 5:
            self.say("::error::Cloudflare deploy failed 5 times in a row")
            self.red = True
        if self.cf_failures and self.cf_failures % 5 == 0 and self.store_mode != "on":
            self.alert(ALERT_PAGES, "The Cloudflare deploy has failed 5 times in a row. The app host serves the last good feed until it recovers.")
        if self.store_failures == 5:
            self.say("::error::Feed store failed 5 times in a row")
            self.red = True
        if self.store_failures and self.store_failures % 5 == 0 and self.store_mode == "on":
            self.alert(ALERT_STORE, "The feed store has failed 5 times in a row. The app host serves the last good feed until it recovers.")
        if self.failures == 5:
            self.say("::error::Restore, build or GitHub publish failed 5 times in a row")
            self.red = True
            self.alert(ALERT_BUILD, "Restore, build or the GitHub publish has failed 5 times in a row.")

    def prepare(self, now):
        if self.want_fetch:
            self.restore()
        self.clean = False
        slow_first = self.fresh_restore or (self.force_slow and not cadence.in_day_window(now))
        if slow_first and self.have_dist:
            self.run_slow_lane(now)
        return slow_first, self.build()

    def run_iteration(self, now, mark):
        self.iteration += 1
        self.force = False
        cf_ok = False
        store_ok = False
        outcome = ""
        failures_before = self.failures
        nothing_before = self.nothing
        with self.group(f"Publish {self.iteration}: build details"):
            slow_first, code = self.prepare(now)
        if code == 0:
            self.clean = True
            cf_ok, store_ok, outcome = self.publish_channels(now, self.env.now() - now)
        else:
            self.note_build_failure(code)
        gh_ok = outcome == "ok"
        published = store_ok or cf_ok or gh_ok
        self.report(now, code, store_ok if self.store_mode == "on" else cf_ok, outcome)
        app_published = self.app_updated(cf_ok, store_ok, gh_ok)
        self.fast_ok = app_published
        if app_published:
            self.record_publish(now)
            self.send_hint()
            self.notify()
        if published:
            self.nothing = 0
        elif code != 0 or outcome != "skipped":
            self.nothing += 1
        self.last_mark = mark
        self.plan_retry(app_published, published, failures_before, nothing_before)
        self.last_publish = now
        if code == 0 and not self.force:
            with self.group(f"Publish {self.iteration}: history and news"):
                if not slow_first and self.run_slow_lane(now):
                    self.force = True
                self.refresh_news()
        self.raise_alarms()
        if self.nothing >= 5:
            self.say("::error::Nothing could be published 5 times in a row")
            return False
        return True

    def deploy_news(self):
        left = self.time_left()
        if left is not None and left < NEWS_DEPLOY_MIN:
            self.say("::warning::News is saved, but there was no time left to send it to the app")
            return
        now = self.env.now()
        pages = self.mirror and self.pages_mode == "every"
        if not pages and not self.store_active():
            return
        ready, log = self.assemble_site()
        if pages:
            self.deploy_cloudflare(now, 0, ready, log)
        if self.store_active():
            self.sync_store(now, True, ready)
        self.env.rmtree("site")

    def flush(self):
        now = self.env.now()
        keep_news = self.news_unsaved and not cadence.in_day_window(now)
        if not (self.clean and self.have_dist and (keep_news or self.last_gh < self.last_publish)):
            return
        if not keep_news and now - self.last_gh < GITHUB_PUSH_SPACING:
            return
        left = self.time_left()
        if left is not None and left < FLUSH_MIN:
            if keep_news:
                self.say("::warning::News is not saved, no time left in this run")
            return
        verified = (
            self.env.run([self.python, VERIFY, "dist"], env=self.child_env("GHEYMAT_PAYLOAD_KEY"), timeout=self.bounded(None))[0] == 0
        )
        pushed = verified and self.push_pages("Publish final")
        self.env.rmtree("dist/.git")
        if not pushed:
            self.say("::warning::Final GitHub push failed")
            return
        self.last_gh = self.env.now()
        self.news_unsaved = False
        if keep_news and self.force:
            self.deploy_news()

    def state_path(self):
        directory = self.environ.get("GHEYMAT_STATE_DIR", "")
        return f"{directory}/{STATE_FILE}" if directory else ""

    def load_state(self):
        path = self.state_path()
        if not path:
            return False
        try:
            state = json.loads(self.env.read_text(path))
            if not isinstance(state, dict) or not is_recent(state.get("saved_at"), self.started or self.env.now()):
                return False
            intact = (
                state.get("want_fetch") is False
                and state.get("have_dist") is True
                and self.env.exists("dist/d")
            )
        except Exception:
            return False
        now = self.env.now()
        for name in STATE_FIELDS:
            value = state.get(name)
            if type(value) is not type(getattr(self, name)):
                continue
            if name in STAMP_FIELDS and value > now:
                continue
            setattr(self, name, value)
        self.hot_until = max(0, min(self.hot_until, int(state["saved_at"]) + cadence.HOT_SECONDS))
        alerted = state.get("alerted")
        if isinstance(alerted, list) and all(isinstance(item, str) for item in alerted):
            self.alerted = set(alerted)
        self.seeded = True
        if intact:
            self.have_dist = True
            self.want_fetch = False
        else:
            self.have_dist = False
            self.want_fetch = True
            self.fresh_restore = True
        return True

    def save_state(self):
        path = self.state_path()
        if not path:
            return
        state = {name: getattr(self, name) for name in STATE_FIELDS}
        state["alerted"] = sorted(self.alerted)
        state["saved_at"] = self.env.now()
        try:
            self.env.mkdir(self.environ["GHEYMAT_STATE_DIR"])
            self.env.write_text(path, json.dumps(state))
        except Exception:
            if not self.save_warned:
                self.save_warned = True
                self.say("::warning::Loop state could not be saved")

    def serve(self):
        self.apply_knobs()
        carried = self.load_state()
        if not carried:
            self.env.remove(self.environ["GHEYMAT_LIVE_STATE"])
        minutes = self.environ.get("PUBLISH_LOOP_MINUTES", "")
        deadline = self.env.now() + (int(minutes) if DIGITS.fullmatch(minutes) else 3) * 60
        self.set_hard()
        if self.hard is not None:
            deadline = min(deadline, self.usable_end() - ITERATION_MIN)
        if not carried or not self.slow_ok_at:
            self.slow_ok_at = self.env.now()
        while self.env.now() < deadline:
            mark = self.poll()
            now = self.env.now()
            if not self.is_due(now, now - self.last_publish, mark):
                self.env.sleep(self.poll_gap(now, deadline, now - self.last_publish))
                continue
            ok = self.run_iteration(now, mark)
            if not ok:
                self.nothing = 0
            self.save_state()
            if not ok:
                return 2
        self.flush()
        self.save_state()
        return 1 if self.red else 0

    def run(self):
        self.configure()
        if self.hours and not cadence.in_window(self.env.now()):
            self.say("Outside publishing hours")
            return 0
        if not self.start():
            return 1
        code = self.serve()
        return 1 if code == 2 else 0


def main():
    failures = []
    loop = Loop(Env(), os.environ, make_poll(failures), python=sys.executable)
    try:
        return loop.run()
    finally:
        if failures:
            loop.say(f"::warning::{len(failures)} freshness checks failed ({', '.join(sorted(set(failures)))})")


if __name__ == "__main__":
    sys.exit(main())
