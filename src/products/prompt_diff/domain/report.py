"""A comparison as Markdown, for a pull request comment."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .compare import STATUSES

TITLES = {
    "regressed": "regressed", "less_reliable": "less reliable", "fixed": "fixed", "more_reliable": "more reliable",
    "same_fail": "still failing", "same_pass": "still passing", "undecided": "undecided",
}
WORSE = {"regressed", "less_reliable", "same_fail"}


def to_markdown(name: str, result: Mapping[str, Any]) -> str:
    cases = result["cases"]
    lines = [f"## Prompt diff: {_code(name)}", ""]
    if changed := [c for status in STATUSES[:-1] for c in cases if c["status"] == status]:
        lines += ["| Case | Change | Before | After | Failures after |", "|---|---|---|---|---|"]
        for c in changed:
            # An assertion that failed now and then before is not new, and can still be what got worse.
            failures = c["new_failures"] or (c["new"]["failures"] if c["status"] in WORSE else [])
            why = "; ".join(f"{r['label']}: {r['detail']}" for r in failures) or "; ".join(c["new"]["notes"])
            lines.append(
                f"| {_code(c['id'])} | {TITLES[c['status']]} | {_share(c['old'])} | {_share(c['new'])} | {_code(why)} |"
            )
        lines.append("")
    counts = [f"{sum(c['status'] == s for c in cases)} {TITLES[s]}" for s in STATUSES]
    lines.append(f"{len(cases)} cases: {', '.join(counts)}")
    if (p := result["p_value"]) is not None:
        lines.append(f"Overall shift: exact McNemar p = {p:.3f} ({explain(p)})")
    if text := result["text"]:
        lines += ["", *(f"- Rule changed or removed: {_code(rule)}" for rule in text["removed_rules"])]
    return "\n".join(lines).rstrip() + "\n"


def explain(p_value: float) -> str:
    return "unlikely to be chance" if p_value < 0.05 else "could be chance; add cases to be sure"


def _share(side: Mapping[str, Any]) -> str:
    return f"{side['passed']}/{side['passed'] + side['failed'] + side['undecided']}"


def _code(text: str) -> str:
    """As code, so that text from a model cannot add links, images or mentions."""
    text = " ".join(text.replace("`", "'").split()).replace("|", "\\|")
    return f"`{text}`" if text else ""
