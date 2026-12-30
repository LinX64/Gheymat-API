import base64
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import forecast_track
import headline_log

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"
TEXT = (WORKFLOWS / "report.yml").read_text()
PUBLISH = (WORKFLOWS / "gheymat-latest.yml").read_text()


def job(name):
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z-]+:\n|\Z)", TEXT, re.DOTALL | re.MULTILINE)
    assert match
    return match.group(1)


def test_report_job_conditions():
    body = job("report")
    assert "needs:" not in body
    assert "github.ref == 'refs/heads/master' &&" in body
    assert "continue-on-error: true" in body
    assert "timeout-minutes: 4" in body
    assert "contents: read" in body and "actions: read" in body and "write" not in body.split("steps:")[0]


def test_report_job_is_state_free():
    body = job("report")
    assert "cache/save" not in body
    assert "actions/cache/restore@" in body
    assert "gh cache" not in body and "cache delete" not in body
    assert body.count("actions/cache/") == 1


def test_report_has_no_lead_secret():
    assert "LEAD" not in TEXT


def test_publish_workflow_has_no_idle_report_or_self_start():
    for name in ("idle", "report"):
        assert not re.search(rf"^  {name}:", PUBLISH, re.MULTILINE)
    assert "idle.py" not in PUBLISH and "force_report" not in PUBLISH
    assert not (WORKFLOWS / "watchdog.yml").exists()
    assert not re.search(r"^  gate:", PUBLISH, re.MULTILINE) and "needs" not in PUBLISH and "publish:" in PUBLISH


def test_publish_step_gets_the_extra_sources_secret_and_deploy_steps_do_not():
    assert "GHEYMAT_AI_SOURCES_EXTRA: ${{ secrets.GHEYMAT_AI_SOURCES_EXTRA }}" in PUBLISH
    assert PUBLISH.count("GHEYMAT_AI_SOURCES_EXTRA:") == 1


def test_every_publish_step_after_the_window_check_needs_an_open_window():
    steps = PUBLISH.split("\n    steps:\n")[1].split("\n      - ")
    ids = [index for index, body in enumerate(steps) if "id: window" in body]
    assert len(ids) == 1 and "run: python3 tools/window.py" in steps[ids[0]]
    later = steps[ids[0] + 1:]
    assert later
    for body in later:
        condition = re.search(r"^        if: (.+)$", body, re.MULTILINE)
        assert condition and "steps.window.outputs.open == 'true'" in condition.group(1), body
        assert "||" not in condition.group(1), body


def test_report_runs_on_a_schedule_through_the_closed_hours():
    head = TEXT.split("\njobs:\n")[0]
    crons = re.findall(r"- cron: '(\d+) (\d+) \* \* \*'", head)
    assert len(crons) == 4
    hours = {int(h) for _, h in crons}
    assert hours <= set(range(14, 24)) | {0, 1, 2, 3}
    assert {14, 23, 0, 3} <= hours
    assert "workflow_dispatch:" in head


def test_report_secrets_only_in_build_step():
    body = job("report")
    before = body.split("- name: Build report")[0]
    step = body.split("- name: Build report")[1].split("- name: Upload report")[0]
    for name in ("GHEYMAT_PAYLOAD_KEY", "GHEYMAT_OWNER_PUBKEY"):
        assert name in step
    assert "GHEYMAT_PAYLOAD_KEY" not in before
    assert "GHEYMAT_SIGNING_KEY" not in TEXT
    assert "GHEYMAT_OWNER_PUBKEY" not in before
    assert body.count("GHEYMAT_OWNER_PUBKEY") == step.count("GHEYMAT_OWNER_PUBKEY")


def test_report_upload_pinned_with_retention():
    body = job("report")
    assert re.search(r"actions/upload-artifact@[0-9a-f]{40} ", body)
    assert "retention-days: 14" in body
    assert "steps.check.outputs.name" in body


def test_force_input_declared():
    head = TEXT.split("\njobs:\n")[0]
    assert "force_report:" in head and "type: boolean" in head


def test_all_actions_pinned_to_full_sha():
    for line in re.findall(r"uses: (\S+)", TEXT + PUBLISH):
        if line.startswith("./"):
            continue
        assert re.search(r"@[0-9a-f]{40}$", line), line


def test_the_day_is_claimed_only_after_an_evaluated_report():
    body = job("report")
    order = [body.index(f"- name: {n}") for n in ("Check today", "Python and dependencies", "Restore feed state",
                                                    "Build report", "Upload report", "Mark the day", "Claim the day")]
    assert order == sorted(order)
    for name in ("Mark the day", "Claim the day"):
        assert ("if: steps.run.outputs.evaluated == 'true' && steps.run.outputs.report != 'true'\n"
                in step(body, name))
    assert "steps.check.outputs.name" in step(body, "Claim the day")
    final = step(body, "Upload report")
    assert "steps.run.outputs.report == 'true'" in final and "overwrite: true" in final


def test_nothing_gets_a_token_it_does_not_need_and_the_build_step_is_capped():
    build = job("report").split("- name: Build report")[1].split("- name: Warn when nothing was produced")[0]
    assert "GH_TOKEN" not in build and "timeout-minutes: 3" in build


def test_warning_depends_on_evaluation_not_export():
    body = job("report")
    warn = body.split("- name: Warn when nothing was produced")[1].split("- name: Upload report")[0]
    assert "if: always() && steps.check.outputs.skip == 'false' && steps.run.outputs.evaluated != 'true'" in warn
    assert "REPORT_KEYED" not in TEXT


def step(text, name):
    return text.split(f"- name: {name}\n")[1].split("- name: ")[0]


def test_the_state_copy_is_kept_only_after_a_checked_lookup():
    body = job("report")
    keep = step(body, "Keep state copy")
    assert re.search(r"actions/upload-artifact@[0-9a-f]{40} ", keep)
    assert "retention-days: 90" in keep and "name: state-copy" in keep and "path: .report-out/state.bin" in keep
    assert "steps.run.outputs.copy == 'true' && steps.previous.outcome == 'success'" in keep
    assert body.index("- name: Last state copy") < body.index("- name: Build report")
    lookup = step(body, "Last state copy")
    assert "id: previous" in lookup and 'head_branch == "master"' in lookup and "head_repository_id" in lookup
    assert lookup.count("timeout 15 gh ") == 2


def test_the_state_copy_is_brought_back_before_the_loop():
    order = [PUBLISH.index(f"- name: {n}") for n in ("Restore feed state", "Bring back state copy", "Publish prices")]
    assert order == sorted(order)
    back = step(PUBLISH, "Bring back state copy")
    assert "if: inputs.state_run != ''" in back and "STATE_RUN: ${{ inputs.state_run }}" in back
    assert PUBLISH.count("inputs.state_run") == 2
    assert "${{" not in back.split("run: |\n")[1]


KEY = bytes(range(32))


def log_of(day):
    return forecast_track._encrypt(headline_log.derive(KEY, forecast_track.INFO), [{"date": day, "codes": {}}])


def artifact(run=1, branch="master", head=7, expired=False):
    return {"created_at": "2026-11-01T00:00:00Z", "expired": expired,
            "workflow_run": {"id": run, "head_branch": branch, "head_repository_id": head, "repository_id": 7}}


def bring_back(tmp_path, copy, found=None, run="1", check=True):
    stub = tmp_path / "bin" / "gh"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\nif [ "$1" = api ]; then jq -r "$4" "$FOUND"; exit; fi\n'
                    'while [ "$1" != "-D" ]; do shift; done\nmkdir -p "$2"\ncp "$COPY" "$2/state.bin"\n')
    stub.chmod(0o755)
    (tmp_path / "copy.bin").write_bytes(copy)
    (tmp_path / "found.json").write_text(json.dumps({"artifacts": [artifact()] if found is None else found}))
    script = textwrap.dedent(step(PUBLISH, "Bring back state copy").split("run: |\n")[1])
    env = {**os.environ, "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}", "COPY": str(tmp_path / "copy.bin"),
           "FOUND": str(tmp_path / "found.json"), "RUNNER_TEMP": str(tmp_path / "runner"), "STATE_RUN": run,
           "GH_REPO": "o/r"}
    return subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=check)


@pytest.mark.parametrize("found,run", [
    ([], "1"),
    ([artifact(branch="develop")], "1"),
    ([artifact(head=8)], "1"),
    ([artifact(expired=True)], "1"),
    ([artifact()], "1/../2"),
], ids=["no-copy", "other-branch", "other-repository", "expired", "not-a-run-id"])
def test_a_state_copy_is_taken_only_from_a_master_run_of_this_repository(tmp_path, found, run):
    done = bring_back(tmp_path, log_of("2026-11-01"), found, run, check=False)
    assert done.returncode != 0
    assert not (tmp_path / ".feed-state").exists()


@pytest.mark.parametrize("live,unreadable,target", [
    (None, None, "forecast-log.bin"),
    (log_of("2026-11-09"), None, "forecast-log.bin.corrupt"),
    (log_of("2026-11-09"), b"unreadable", "forecast-log.bin.corrupt"),
], ids=["no-log", "log", "log-and-old-backup"])
def test_the_restore_step_never_overwrites_state(tmp_path, live, unreadable, target):
    feed = tmp_path / ".feed-state"
    feed.mkdir()
    if live is not None:
        (feed / "forecast-log.bin").write_bytes(live)
    if unreadable is not None:
        (feed / "forecast-log.bin.corrupt").write_bytes(unreadable)
    copy = log_of("2026-11-01")
    bring_back(tmp_path, copy)
    assert (feed / target).read_bytes() == copy
    if live is not None:
        assert (feed / "forecast-log.bin").read_bytes() == live
    aside = [p.read_bytes() for p in feed.glob("forecast-log.bin.corrupt.*")]
    assert aside == ([] if unreadable is None else [unreadable])
    state = forecast_track.open_state(feed, lambda *_: None,
                                      {"GHEYMAT_STATE_KEY": base64.b64encode(KEY).decode()})
    assert sorted(state["records"]) == ["2026-11-01"] + ([] if live is None else ["2026-11-09"])
