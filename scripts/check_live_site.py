"""Check that the live Vinlocus pages still have the structure the parser expects.

The fixture tests catch changes in this code. They cannot catch Munskänkarna
changing its markup, because an unchanged fixture keeps passing. This reads
the public site, anonymously, and checks structure only: that releases are
found and classified, that the newest release page is recognised, and that a
named wine can be extracted from it. Prices and scores are never pinned; they
change every week, and some are only shown to members.

Run on a schedule, outside pull-request CI, so a temporary outage of the site
does not block development. It makes three requests, through the same client
and throttle the integration uses.

    python scripts/check_live_site.py
"""

from __future__ import annotations

import asyncio
import os
import sys

from custom_components.munskankarna.api import MunskankarnaClient
from custom_components.munskankarna.const import DEFAULT_KINDS, KIND_TILLFALLIGT


class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures = 0

    def ok(self, text: str) -> None:
        self.lines.append(f"- ✅ {text}")

    def warn(self, text: str) -> None:
        self.lines.append(f"- ⚠️ {text}")

    def fail(self, text: str) -> None:
        self.failures += 1
        self.lines.append(f"- ❌ {text}")

    def publish(self) -> None:
        body = "## Live site structure check\n\n" + "\n".join(self.lines) + "\n"
        print(body)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(body)


async def check(report: Report) -> None:
    async with MunskankarnaClient() as client:
        releases = await client.async_fetch_releases()
        if not releases:
            report.fail("The release index parsed to no releases at all")
            return
        report.ok(f"The release index lists {len(releases)} releases")

        by_kind: dict[str, list] = {}
        for release in releases:
            by_kind.setdefault(release["kind"], []).append(release)

        for kind in DEFAULT_KINDS:
            found = by_kind.get(kind, [])
            dated = [r for r in found if r.get("date")]
            if not found:
                report.fail(f"No release classified as `{kind}`")
            elif not dated:
                report.fail(f"`{kind}`: {len(found)} release(s), none with a date")
            else:
                newest = max(r["date"] for r in dated)
                report.ok(f"`{kind}`: {len(found)} release(s), newest {newest}")

        if not client.more_links:
            report.warn("No per-type 'more' links found; deeper history cannot be backfilled")

        current = sorted(
            (r for r in by_kind.get(KIND_TILLFALLIGT, []) if r.get("date")),
            key=lambda r: r["date"],
            reverse=True,
        )
        if not current:
            return
        release = current[0]
        result = await client.async_fetch_release(release["id"], release["title"])

        if not result.get("page_valid", True):
            report.fail(f"`{release['id']}` was not recognised as a release page")
            return
        wines = result["wines"]
        named = [w for w in wines if w.get("name")]
        if not named:
            report.fail(f"`{release['id']}`: no named wine could be extracted")
            return
        report.ok(f"`{release['id']}`: {len(wines)} wines, e.g. “{named[0]['name']}”")

        for field, label in (
            ("price_sek", "a price"),
            ("country", "a country"),
            ("color", "a colour"),
            ("article_number", "an article number"),
            ("score", "a score"),
        ):
            have = sum(1 for w in wines if w.get(field) not in (None, "", "other"))
            if have:
                report.ok(f"{have}/{len(wines)} wines have {label}")
            elif field == "score":
                # Scores can be members-only; anonymous access is not a fault.
                report.warn("No wine has a score (possibly members-only when anonymous)")
            else:
                report.fail(f"No wine has {label}")

        for warning in result.get("warnings") or []:
            report.warn(f"Parser warning: {warning}")


def main() -> int:
    report = Report()
    try:
        asyncio.run(check(report))
    except Exception as err:  # noqa: BLE001 - every failure is a finding here
        report.fail(f"The check could not complete: {type(err).__name__}: {err}")
    report.publish()
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
