import re

RATES = re.compile(r"^latest: (\d+) rates", re.MULTILINE)
CHANGED = re.compile(r"^Changed rows: (.+) \(of \d+\)$", re.MULTILINE)
PAGES = {"ok": "updated", "skipped": "not due yet", "failed": "failed"}
SUMMARY_HEAD = (
    "### Publishes in this run\n\n"
    "Every run keeps publishing for about 3 minutes, so its length is fixed. "
    "The speed is in the column \"Live after\".\n\n"
    "| Publish | Time (UTC) | Live after | Prices | Changed | App host | GitHub Pages |\n"
    "|---|---|---|---|---|---|---|\n"
)


def counts(output):
    rates = RATES.search(output)
    changed = CHANGED.search(output)
    return (
        int(rates.group(1)) if rates else None,
        sum(int(number) for number in re.findall(r"\d+", changed.group(1))) if changed else None,
    )


def shown(value, unit=""):
    return "-" if value is None else f"{value}{unit}"


def headline(number, code, reached, live_after, rates, changed, pages):
    if code != 0:
        return f"❌ Publish {number} failed while building (code {code})"
    state = f"✅ Publish {number} is live after {live_after} s" if reached else f"❌ Publish {number} did not reach the app host"
    return f"{state} | {shown(rates)} prices, {shown(changed)} changed | GitHub Pages: {PAGES.get(pages, '-')}"


def summary_row(number, clock, code, reached, live_after, rates, changed, pages):
    if code != 0:
        host = "build failed"
    else:
        host = "live" if reached else "failed"
    after = shown(live_after if reached else None, " s")
    return f"| {number} | {clock} | {after} | {shown(rates)} | {shown(changed)} | {host} | {PAGES.get(pages, '-')} |\n"
