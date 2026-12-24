import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / ".github/workflows/ci.yml").read_text()


def test_pytest_step_prints_python_coverage_with_an_exact_pin():
    match = re.search(r"- name: Tests \(.*Python only\)\n(.*?)(?=\n      - name:)", TEXT, re.S)
    assert match
    step = match.group(1)
    assert "pytest -q -n auto --durations=15 --cov=tools --cov-report=term-missing --cov-fail-under=95\n" in step + "\n"
    assert "COVERAGE_CORE: sysmon\n" in step
    assert "pytest" not in (ROOT / "requirements.txt").read_text()
    assert re.search(r"^pytest-cov==\d+\.\d+\.\d+", (ROOT / "requirements-dev.txt").read_text(), re.M)


@pytest.mark.parametrize("name", ["requirements", "requirements-sources", "requirements-dev", "requirements-research"])
def test_every_python_dependency_is_pinned_and_hashed(name):
    lock = (ROOT / f"{name}.txt").read_text()
    entries = re.split(r"\n(?=[A-Za-z0-9])", "\n" + lock)[1:]
    assert entries
    for entry in entries:
        assert re.match(r"[A-Za-z0-9_.-]+==[^ ]+", entry) and "--hash=sha256:" in entry, entry
    for line in (ROOT / f"{name}.in").read_text().split("\n"):
        if line and not line.startswith("-"):
            assert "==" in line and re.search(rf"^{re.escape(line)} ", lock, re.M), line


def test_installs_require_hashes():
    action = (ROOT / ".github/actions/setup-python-deps/action.yml").read_text()
    assert "pip install -q --require-hashes --only-binary :all: -r requirements.txt\n" in action + "\n"
    assert "pip install -q --require-hashes -r requirements.txt -r requirements-sources.txt -r requirements-dev.txt\n" in TEXT


def test_pull_requests_install_and_start_the_deploy_tool():
    step = re.search(r"- name: Deploy tool\n(.*?)(?=\n      - name:|\n  [a-z-]+:\n)", TEXT, re.S).group(1)
    assert "npm ci --ignore-scripts --prefix tools/wrangler\n" in step
    assert "tools/wrangler/node_modules/.bin/wrangler --version" in step


def test_publish_workflow_limits():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    job = publish[publish.index("\n  publish:"):]
    assert "\n    timeout-minutes: 5\n" in job
    story = job[job.index("- name: Instagram price story"):]
    assert "timeout-minutes: 1\n" in story
    for path in ("requirements.txt", "tools/**"):
        assert f"      - '{path}'\n" in publish
    assert "hashFiles('tools/wrangler/package-lock.json')" in publish


def test_the_deploy_tool_cache_needs_an_exact_match_and_a_finished_install():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    steps = [part for part in publish.split("\n      - ") if "path: tools/wrangler/node_modules\n" in part]
    assert len(steps) == 2
    assert all("restore-keys" not in step for step in steps)
    assert len({re.search(r"key: (.*)", step).group(1) for step in steps}) == 1
    assert "hashFiles('tools/wrangler/node_modules/.installed') != ''" in steps[1]


def test_a_broken_deploy_tool_is_dropped_before_the_new_one_is_saved():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    steps = {part.split("\n", 1)[0]: part for part in publish.split("\n      - ")}
    names = list(steps)
    assert names.index("name: Drop broken deploy tool") < names.index("name: Save deploy tool")
    drop, save = steps["name: Drop broken deploy tool"], steps["name: Save deploy tool"]
    assert "hashFiles('tools/wrangler/.replace') != ''" in drop
    assert "!(steps.tool.outputs.cache-hit == 'true' && hashFiles('tools/wrangler/.replace') == '')" in save
    assert re.search(r"TOOL_KEY: (.*)", drop).group(1) == re.search(r" key: (.*)", save).group(1)


def test_the_loop_ends_before_its_step_is_killed():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    step = publish[publish.index("- name: Run loop"):]
    minutes = int(re.search(r"timeout-minutes: (\d+)", step).group(1))
    hard = int(re.search(r'PUBLISH_HARD_SECONDS: "(\d+)"', step).group(1))
    assert hard < minutes * 60


def test_the_publish_install_includes_the_page_parser():
    lock = (ROOT / "requirements.txt").read_text()
    for name in ("beautifulsoup4", "soupsieve", "typing-extensions"):
        assert re.search(rf"^{name}==\d", lock, re.M), name
