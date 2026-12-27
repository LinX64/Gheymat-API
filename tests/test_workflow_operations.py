import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"
OPERATIONS = (WORKFLOWS / "report.yml").read_text()
CHECKS = (WORKFLOWS / "ci.yml").read_text()
TELEGRAM_CRONS = ["30 6 * * 1,3,6", "0 9 * * *"]
SUGGESTION_CRONS = ["41 5 * * *", "41 7 * * *"]
REPORT_CRONS = re.findall(r"- cron: '([^']+)'", OPERATIONS)
DEPLOY = {"test", "deploy"}
MASTER = "refs/heads/master"


def jobs(text):
    parts = re.split(r"^  ([a-z-]+):\n", text.split("\njobs:\n")[1], flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def condition(body):
    match = re.search(r"^    if: (?:>-\n((?:      .*\n)+)|(.+)\n)", body, re.MULTILINE)
    return " ".join((match.group(1) or match.group(2)).split()) if match else None


def holds(expression, context):
    python = expression.replace("&&", " and ").replace("||", " or ")
    python = re.sub(r"\b(?:github|inputs|vars|needs)(?:\.\w+)+", lambda m: f"context.get({m.group(0)!r})", python)
    return eval(python, {"context": context})


def started(event, ref=MASTER, cron=None, inputs=None, enabled=None, recording=None):
    context = {"github.event_name": event, "github.ref": ref, "github.event.schedule": cron,
               "vars.TELEGRAM_CHANNEL_ENABLED": enabled, "vars.SUGGESTION_RECORD": recording,
               **{f"inputs.{name}": value for name, value in (inputs or {}).items()}}
    return {name for name, body in jobs(OPERATIONS).items() if holds(condition(body), context)}


def defaults():
    block = OPERATIONS.split("  workflow_dispatch:\n    inputs:\n")[1].split("\npermissions:")[0]
    parts = re.split(r"^      (\w+):\n", block, flags=re.MULTILINE)
    return {name: re.search(r"^        default: (\S+)$", body, re.MULTILINE).group(1)
            for name, body in zip(parts[1::2], parts[2::2])}


def test_there_are_at_most_three_workflows():
    assert sorted(p.name for p in WORKFLOWS.glob("*.y*ml")) == ["ci.yml", "gheymat-latest.yml", "report.yml"]


def test_a_dispatch_without_inputs_starts_only_the_report():
    assert "required: true" not in OPERATIONS
    assert defaults() == {"job": "report", "force_report": "false", "live": "false", "trial": "false",
                          "model": "claude-haiku-5-5", "mode": "check"}
    for enabled in (None, "true"):
        assert started("workflow_dispatch", inputs=defaults(), enabled=enabled) == {"report"}
        assert started("workflow_dispatch", enabled=enabled) == {"report"}


@pytest.mark.parametrize("job,enabled,expected", [
    ("report", "true", {"report"}),
    ("day-record", "true", {"day-record"}),
    ("news-read", "true", {"news-read"}),
    ("news-compare", "true", {"compare"}),
    ("suggestion-record", "true", set()),
    ("live-documents", "true", {"live-documents"}),
    ("telegram", "true", {"telegram"}),
    ("telegram", None, set()),
    ("telegram", "false", set()),
    ("deploy-api-pro-worker", "true", DEPLOY),
])
def test_a_manual_choice_starts_only_its_own_jobs(job, enabled, expected):
    assert started("workflow_dispatch", inputs={**defaults(), "job": job}, enabled=enabled) == expected


def test_each_schedule_starts_only_its_own_job():
    assert REPORT_CRONS and not set(REPORT_CRONS) & set(TELEGRAM_CRONS)
    assert re.findall(r'- cron: "([^"]+)"', OPERATIONS) == TELEGRAM_CRONS + SUGGESTION_CRONS
    for cron in REPORT_CRONS:
        for enabled in (None, "true"):
            assert started("schedule", cron=cron, enabled=enabled) == {"report"}
    for cron in TELEGRAM_CRONS:
        assert started("schedule", cron=cron, enabled="true") == {"telegram"}
        assert started("schedule", cron=cron) == set()
    for cron in SUGGESTION_CRONS:
        assert started("schedule", cron=cron, enabled="true") == set()
        assert started("schedule", cron=cron, enabled="true", recording="on") == {"suggestion-record"}


def test_the_suggestion_record_is_off_until_its_variable_is_on():
    inputs = {**defaults(), "job": "suggestion-record"}
    for value, expected in ((None, set()), ("off", set()), ("true", set()), ("on", {"suggestion-record"})):
        assert started("workflow_dispatch", inputs=inputs, recording=value) == expected
    assert started("workflow_dispatch", ref="refs/heads/develop", inputs=inputs, recording="on") == set()
    assert started("push", recording="on") == DEPLOY


def test_the_suggestion_record_claims_the_day_before_it_asks():
    body = jobs(OPERATIONS)["suggestion-record"]
    names = re.findall(r"^      - name: (.+)$", body, re.MULTILINE)
    assert names[-5:] == ["Check the day", "Claim the day", "Restore feed state", "Record the day", "Keep the sealed days"]
    claim, record = (body.split(f"- name: {name}\n")[1].split("      - name: ")[0] for name in ("Claim the day", "Record the day"))
    assert "continue-on-error" not in claim and "ANTHROPIC_API_KEY" in record and body.count("ANTHROPIC_API_KEY") == 2
    assert "cache/save" not in body and "    timeout-minutes: 5\n" in body


def test_a_master_push_starts_only_the_worker_deploy():
    assert "  push:\n    branches: [master]\n    paths:\n      - 'api-pro-worker/**'\n" in OPERATIONS
    assert started("push", enabled="true") == DEPLOY


def test_master_only_jobs_stay_off_other_branches():
    for job in ("report", "news-compare", "deploy-api-pro-worker"):
        assert started("workflow_dispatch", ref="refs/heads/develop", inputs={**defaults(), "job": job}) == set()


def test_only_the_hand_records_can_be_started_from_a_feature_branch():
    for job in ("day-record", "news-read", "live-documents"):
        inputs = {**defaults(), "job": job}
        assert started("workflow_dispatch", ref="refs/heads/feat/day-record", inputs=inputs) == {job}


def test_each_job_has_its_own_group_permissions_and_secrets():
    assert "\npermissions: {}\n" in OPERATIONS
    assert "\nconcurrency:" not in OPERATIONS
    found = {}
    for name, body in jobs(OPERATIONS).items():
        head = body.split("    steps:\n")[0]
        found[name] = (
            re.search(r"    concurrency:\n      group: (\S+)\n      cancel-in-progress: false\n", head).group(1),
            re.findall(r"^      (\w+): (read|write)$", head, re.MULTILINE),
            sorted(set(re.findall(r"secrets\.(\w+)", body))),
        )
    read = [("contents", "read")]
    state = ["GHEYMAT_OWNER_PUBKEY", "GHEYMAT_PAYLOAD_KEY", "GHEYMAT_STATE_KEY"]
    assert found == {
        "report": ("gheymat-report", [*read, ("actions", "read")], sorted([*state, "GITHUB_TOKEN"])),
        "day-record": ("gheymat-day-record", [*read, ("actions", "read")],
                       ["GHEYMAT_PAYLOAD_KEY", "GHEYMAT_STATE_KEY", "GITHUB_TOKEN"]),
        "news-read": ("gheymat-news-read", [*read, ("actions", "read")],
                      ["ANTHROPIC_API_KEY", "GHEYMAT_PAYLOAD_KEY", "GHEYMAT_STATE_KEY", "GITHUB_TOKEN"]),
        "compare": ("gheymat-news-eval", read, sorted([*state, "ANTHROPIC_API_KEY"])),
        "suggestion-record": ("gheymat-suggestion-record", [*read, ("actions", "read")],
                              ["ANTHROPIC_API_KEY", "GHEYMAT_PAYLOAD_KEY", "GHEYMAT_STATE_KEY", "GITHUB_TOKEN", "SUGGESTIONS_WITHDRAWN",
                               "SUGGESTION_NEWS_SOURCES"]),
        "live-documents": ("gheymat-live-documents", read, ["GHEYMAT_PAYLOAD_KEY"]),
        "telegram": ("telegram-channel", read, ["TELEGRAM_BOT_TOKEN"]),
        "test": ("deploy-api-pro-worker-test", read, []),
        "deploy": ("deploy-api-pro-worker", read, ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]),
    }
    assert "environment: api-pro-worker\n" in jobs(OPERATIONS)["deploy"]
    assert "needs: test\n" in jobs(OPERATIONS)["deploy"]


def steps(job):
    parts = re.split(r"^      - name: (.+)\n", jobs(CHECKS)[job], flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def checks_started(event):
    return {name for name, body in jobs(CHECKS).items()
            if condition(body) is None or holds(condition(body), {"github.event_name": event})}


def test_a_pull_request_starts_exactly_three_jobs_that_always_report():
    head = CHECKS.split("\njobs:\n")[0]
    assert "  pull_request:\n    branches: [develop, master]\n" in head
    assert "paths" not in head and "matrix" not in CHECKS
    assert list(jobs(CHECKS)) == ["checks", "workers", "mutation", "codeql"]
    for event in ("pull_request", "push"):
        assert checks_started(event) == {"checks", "workers", "codeql"}
    for event in ("schedule", "workflow_dispatch"):
        assert checks_started(event) == {"checks", "workers", "mutation", "codeql"}
    for name, body in jobs(CHECKS).items():
        assert not re.search(r"^    needs:", body, re.MULTILINE) and "\n    timeout-minutes: 5\n" in body
        assert name not in jobs(OPERATIONS)


def test_one_job_scans_every_language():
    body = jobs(CHECKS)["codeql"]
    assert "      contents: read\n      security-events: write\n" in body
    assert "languages: actions, javascript-typescript, python\n" in body
    pins = re.findall(r"github/codeql-action/(init|analyze)@([0-9a-f]{40}) ", body)
    assert [step for step, _ in pins] == ["init", "analyze"] and len({sha for _, sha in pins}) == 1


def test_nothing_checked_before_was_dropped():
    commands = {
        "checks": ["ruff check --output-format=concise tools tests", "--cov-fail-under=95", '/actionlint" -color'],
        "workers": ["--test-coverage-lines=80 scheduler/test/*.test.js", "--test-coverage-lines=80 giveaway/test/*.test.js",
                    "tools/wrangler/node_modules/.bin/wrangler --version", "npm run typecheck", "run: npm test", "biome lint --error-on-warnings",
                    "npx --no-install wrangler deploy --dry-run"],
        "mutation": ["python tests/mutation/mutate.py"],
    }
    for job, expected in commands.items():
        for command in expected:
            assert command in jobs(CHECKS)[job], command


@pytest.mark.parametrize("job,names", [
    ("checks", ["Lint", "Tests (line coverage of tools/, Python only)", "Lint workflows", "Mutation check of the merged lines"]),
    ("workers", ["Scheduler tests", "Giveaway tests", "Node", "Install", "Lint JavaScript and TypeScript", "Typecheck",
                 "Paid API Worker tests", "Lowest covered file of the paid API Worker",
                 "Bundle without install scripts"]),
])
def test_every_independent_step_runs_after_an_earlier_failure(job, names):
    for name in names:
        assert re.search(r"^        if: \$\{\{ !cancelled\(\)", steps(job)[name], re.MULTILINE), name
    assert "continue-on-error" not in jobs(CHECKS)[job]


def test_mutation_runs_weekly_or_by_hand_on_every_target():
    head = CHECKS.split("\njobs:\n")[0]
    assert "cancel-in-progress: true" in head and "github.event.pull_request.number || github.sha }}" in head
    assert "    - cron: '17 2 * * 6'\n" in head and "  workflow_dispatch:\n" in head
    assert "        run: python tests/mutation/mutate.py\n" in steps("mutation")["Mutation check"]


def test_a_merge_to_develop_checks_its_own_lines_inside_the_first_job():
    step = steps("checks")["Mutation check of the merged lines"]
    assert "github.event_name == 'push' && steps.tools.outcome == 'success'" in step
    assert "        run: python tests/mutation/mutate.py --base HEAD^1\n" in step
    assert "          fetch-depth: 2\n" in steps("checks")["Checkout"]
