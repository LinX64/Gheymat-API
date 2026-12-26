import pathlib

TEXT = (pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/gheymat-latest.yml").read_text()


def test_a_quiet_run_gets_no_channel_token():
    for name in ("TELEGRAM_BOT_TOKEN", "INSTAGRAM_TOKEN", "LIVE_NOTIFY_SECRET"):
        assert TEXT.count(f"secrets.{name}") == 1
        assert f"{name}: ${{{{ !inputs.quiet && secrets.{name} || '' }}}}" in TEXT


def test_a_quiet_run_ignores_the_hours_in_both_places():
    assert TEXT.count("GHEYMAT_HOURS: ") == TEXT.count("GHEYMAT_HOURS: ${{ inputs.quiet && 'off' || vars.GHEYMAT_HOURS || 'on' }}") == 2
