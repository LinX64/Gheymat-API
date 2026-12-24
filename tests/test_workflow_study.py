import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / ".github/workflows/forecast-study.yml").read_text()


def step(name):
    return TEXT.split(f"- name: {name}\n")[1].split("- name: ")[0]


def test_the_study_runs_only_on_this_repository_and_ends_soon():
    assert ("if: github.event_name == 'workflow_dispatch' || "
            "github.event.pull_request.head.repo.full_name == github.repository\n") in TEXT
    assert "timeout-minutes: 5\n" in TEXT and "contents: read\n" in TEXT and "write" not in TEXT
    assert "pull_request_target" not in TEXT


def test_a_pull_request_runs_only_the_study_tests():
    assert "workflow_dispatch" not in step("Study tests")
    for name in ("Read the history", "Study", "Upload sealed result"):
        assert re.search(r"^        if: .*github\.event_name == 'workflow_dispatch'", step(name), re.M), name


def test_results_are_sealed_only_to_the_owner_key():
    assert re.findall(r"(\w*PUBKEY): (.+)", TEXT) == [("GHEYMAT_OWNER_PUBKEY", "${{ secrets.GHEYMAT_OWNER_PUBKEY }}")]
    assert "STUDY_PUBKEY" not in (ROOT / "research/forecast_study.py").read_text()


def test_the_training_library_never_shares_a_step_with_a_key():
    for name in ("GHEYMAT_PAYLOAD_KEY", "GHEYMAT_SIGNING_KEY"):
        assert TEXT.count(f"secrets.{name}") == step("Read the history").count(f"secrets.{name}") == 1


def test_the_training_library_stays_out_of_the_publish_path():
    assert "numpy" not in (ROOT / "requirements.txt").read_text()
    for path in (ROOT / "tools").glob("*.py"):
        assert not re.search(r"^\s*(import|from) (numpy|pooled_model|forecast_study)", path.read_text(), re.M), path


def test_actions_are_pinned():
    for line in re.findall(r"uses: (\S+)", TEXT):
        assert line.startswith("./") or re.search(r"@[0-9a-f]{40}$", line), line
