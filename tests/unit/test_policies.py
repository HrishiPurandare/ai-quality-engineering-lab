"""F6 policy scenarios (BR-F01, BR-F02): one owner per fact, and a late section that says what to do first."""

import re

from app.config import settings

POLICIES = {p.name: p.read_text(encoding="utf-8") for p in settings.policies_dir.glob("*.md")}


def _section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, flags=re.MULTILINE | re.DOTALL)
    assert match, f"section {heading!r} not found"
    return match.group(1).strip()


def test_only_the_transfers_policy_says_the_amount_is_returned():
    owners = [name for name, text in POLICIES.items() if "returned to the same account" in text]
    assert owners == ["transfers-and-limits.md"]


def test_late_section_says_dont_send_it_again_first_and_names_the_status():
    late = _section(POLICIES["transfers-and-limits.md"], "Late transfers to other banks")
    first_sentence = late.split(". ")[0]
    assert "don't send it again" in first_sentence
    assert '"On its way"' in late
    assert "refunded" not in late


def test_no_bank_cancel_rule_sits_under_cancelling():
    text = POLICIES["transfers-and-limits.md"]
    rule = "cannot be cancelled in the app once it is confirmed"
    assert rule in _section(text, "Cancelling a transfer")
    assert rule not in _section(text, "When another bank doesn't accept a transfer")
