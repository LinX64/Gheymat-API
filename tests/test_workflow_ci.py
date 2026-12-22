import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / ".github/workflows/ci.yml").read_text()


def test_pytest_step_prints_python_coverage_with_an_exact_pin():
    match = re.search(r"- name: Tests \(.*Python only\)\n(.*?)(?=\n      - name:)", TEXT, re.S)
    assert match
    step = match.group(1)
    assert re.search(r"pip install -q pytest-cov==\d+\.\d+\.\d+\n", step)
    assert "pytest -q --cov=tools --cov-report=term\n" in step + "\n"
    assert "COVERAGE_CORE: sysmon\n" in step
    assert "fail-under" not in step
    assert "pytest-cov" not in (ROOT / "requirements.txt").read_text()
