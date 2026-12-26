import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / ".github/workflows/ci.yml").read_text()
MEASURED = (r"tools/.+\.py|api-pro-worker/(src|scripts)/.+|api-pro-worker/vitest\.config\.mjs|"
            r"(scheduler|giveaway|status)/index\.js|account-mail/(index|template|users)\.js|"
            r"admin/(index|access|ledger|totp)\.js|admin/public/(view|icons)\.js")
UNMEASURED = {"account-mail/entry.js", "admin/public/app.js", "admin/public/signin.js", "admin/scripts/qr.mjs", "admin/scripts/setup.mjs"}


def test_pytest_step_prints_python_coverage_with_an_exact_pin():
    match = re.search(r"- name: Tests \(.*Python only\)\n(.*?)(?=\n      - name:)", TEXT, re.DOTALL)
    assert match
    step = match.group(1)
    assert "pytest -q -n auto --durations=15 --cov=tools --cov=tests/mutation --cov-report=term-missing --cov-fail-under=95\n" in step + "\n"
    assert "COVERAGE_CORE: sysmon\n" in step
    assert "pytest" not in (ROOT / "requirements.txt").read_text()
    assert re.search(r"^pytest-cov==\d+\.\d+\.\d+", (ROOT / "requirements-dev.txt").read_text(), re.MULTILINE)


@pytest.mark.parametrize("name", ["requirements", "requirements-dev"])
def test_every_python_dependency_is_pinned_and_hashed(name):
    lock = (ROOT / f"{name}.txt").read_text()
    entries = re.split(r"\n(?=[A-Za-z0-9])", "\n" + lock)[1:]
    assert entries
    for entry in entries:
        assert re.match(r"[A-Za-z0-9_.-]+==[^ ]+", entry) and "--hash=sha256:" in entry, entry
    for line in (ROOT / f"{name}.in").read_text().split("\n"):
        if line and not line.startswith("-"):
            assert "==" in line and re.search(rf"^{re.escape(line)} ", lock, re.MULTILINE), line


def test_installs_require_hashes():
    action = (ROOT / ".github/actions/setup-python-deps/action.yml").read_text()
    assert "pip install -q --require-hashes --only-binary :all: -r requirements.txt\n" in action + "\n"
    assert "pip install -q --require-hashes -r requirements.txt -r requirements-dev.txt\n" in TEXT


def test_pull_requests_install_and_start_the_deploy_tool():
    step = re.search(r"- name: Deploy tool\n(.*?)(?=\n      - name:|\n  [a-z-]+:\n)", TEXT, re.DOTALL).group(1)
    assert "npm ci --ignore-scripts --prefix tools/wrangler\n" in step
    assert "tools/wrangler/node_modules/.bin/wrangler --version" in step


def test_every_code_file_is_in_a_measured_place():
    patterns = [f"*.{extension}" for extension in ("py", "js", "mjs", "cjs", "ts")]
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", *patterns],
                            cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    code = [name for name in listed if name and not re.search(r"(^|/)tests?/", name)]
    assert code
    assert {name for name in code if not re.fullmatch(MEASURED, name)} == UNMEASURED


@pytest.mark.parametrize("worker", ["scheduler", "giveaway", "status"])
def test_a_node_worker_requires_line_coverage_of_its_source_file(worker):
    assert (f"run: node --test --experimental-test-coverage --test-coverage-include={worker}/index.js "
            f"--test-coverage-lines=80 {worker}/test/*.test.js\n") in TEXT


def test_the_paid_api_worker_measures_coverage_of_each_file():
    config = (ROOT / "api-pro-worker/vitest.config.mjs").read_text()
    assert 'include: ["src/**", "scripts/**"]' in config
    assert "thresholds: { perFile: true, lines: 80, statements: 80 }" in config
    assert "run: npm test -- --coverage\n" in TEXT
    package = (ROOT / "api-pro-worker/package.json").read_text()
    assert re.search(r'"@vitest/coverage-v8": "\d+\.\d+\.\d+"', package)


def test_the_javascript_linter_reads_every_file_and_is_pinned():
    config = json.loads((ROOT / "biome.json").read_text())
    assert config["files"]["includes"][0] == "**/*.{js,mjs,cjs,ts}"
    long_functions = {"noExcessiveLinesPerFunction": {"level": "error", "options": {"maxLines": 60}}}
    assert config["linter"] == {"rules": {"preset": "recommended", "complexity": long_functions}}
    exempt = [entry["includes"] for entry in config["overrides"]
              if "noExcessiveLinesPerFunction" in entry["linter"]["rules"].get("complexity", {})]
    assert exempt == [["**/*.test.{js,ts}"]]
    package = (ROOT / "api-pro-worker/package.json").read_text()
    assert re.search(r'"@biomejs/biome": "\d+\.\d+\.\d+"', package)


def test_publish_workflow_limits():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    job = publish[publish.index("\n  publish:"):]
    assert "\n    timeout-minutes: 5\n" in job
    assert "\n    if: github.ref == 'refs/heads/master'\n" in job
    story = job[job.index("- name: Instagram price story"):]
    assert "timeout-minutes: 1\n" in story
    for path in ("requirements.txt", "tools/**"):
        assert f"      - '{path}'\n" in publish
    assert "hashFiles('tools/wrangler/package-lock.json')" in publish


def test_only_the_package_downloads_are_cached_for_the_deploy_tool():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    assert "path: tools/wrangler/node_modules" not in publish
    steps = [part for part in publish.split("\n      - ") if "path: ~/.npm\n" in part]
    assert len(steps) == 2
    assert len({re.search(r" key: (.*)", step).group(1) for step in steps}) == 1
    assert "hashFiles('tools/wrangler/node_modules/.package-lock.json') != ''" in steps[1]


def test_the_loop_ends_before_its_step_is_killed():
    publish = (ROOT / ".github/workflows/gheymat-latest.yml").read_text()
    step = publish[publish.index("- name: Publish prices"):]
    minutes = int(re.search(r"timeout-minutes: (\d+)", step).group(1))
    hard = int(re.search(r'PUBLISH_HARD_SECONDS: "(\d+)"', step).group(1))
    assert hard < minutes * 60


def test_the_publish_install_includes_the_page_parser():
    lock = (ROOT / "requirements.txt").read_text()
    for name in ("beautifulsoup4", "soupsieve", "typing-extensions"):
        assert re.search(rf"^{name}==\d", lock, re.MULTILINE), name


def test_the_worker_deploy_job_runs_no_install_scripts_or_checks():
    text = (ROOT / ".github/workflows/report.yml").read_text()
    test, deploy = text.split("\n  test:\n")[1].split("\n  deploy:\n")
    assert "secrets." not in test and "environment:" not in test
    assert "run: npm test\n" in test and "run: npm run typecheck\n" in test
    assert "needs: test\n" in deploy and "environment: api-pro-worker\n" in deploy
    assert "run: npm ci --ignore-scripts\n" in deploy and "run: npm ci\n" not in deploy
    assert "npm test" not in deploy and "typecheck" not in deploy
