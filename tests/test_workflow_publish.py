import pathlib
import re

TEXT = (pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/gheymat-latest.yml").read_text()


def test_a_quiet_run_gets_no_channel_token():
    for name in ("TELEGRAM_BOT_TOKEN", "INSTAGRAM_TOKEN", "LIVE_NOTIFY_SECRET"):
        assert TEXT.count(f"secrets.{name}") == 1
        assert f"{name}: ${{{{ !inputs.quiet && secrets.{name} || '' }}}}" in TEXT


def test_a_quiet_run_ignores_the_hours_in_both_places():
    assert TEXT.count("GHEYMAT_HOURS: ") == TEXT.count("GHEYMAT_HOURS: ${{ inputs.quiet && 'off' || vars.GHEYMAT_HOURS || 'on' }}") == 2


def test_the_live_document_check_cannot_fail_or_delay_a_run():
    names = ("Save feed state", "Drop old feed state", "Live documents", "Instagram price story")
    order = [TEXT.index(f"- name: {name}\n") for name in names]
    assert order == sorted(order)
    step = TEXT.split("- name: Live documents\n")[1].split("\n      - name: ")[0]
    assert "        if: steps.window.outputs.open == 'true'\n" in step
    assert "continue-on-error: true\n" in step and "timeout-minutes: 1\n" in step
    assert 'timeout 10 python -u tools/live_documents.py || echo "::warning ' in step
    assert re.findall(r"secrets\.(\w+)", step) == ["GHEYMAT_PAYLOAD_KEY"]
    assert "GITHUB_STEP_SUMMARY" not in step and "gh " not in step
