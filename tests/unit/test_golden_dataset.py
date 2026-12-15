"""The golden dataset is test data, so it is tested like code."""

import json
from collections import Counter

import pytest

from app.config import settings
from evals.dataset import HELDOUT_CATEGORIES, GoldenItem, load_golden, validate


@pytest.fixture(scope="module")
def golden() -> list[GoldenItem]:
    return load_golden()


def test_golden_dataset_is_valid(golden):
    assert validate(golden, settings.policies_dir) == []


def test_golden_dataset_size_and_balance(golden):
    assert 30 <= len(golden) <= 60
    counts = Counter(item.category for item in golden)
    # Enough negative cases to measure refusals, and every policy file is covered.
    assert counts["out_of_scope"] >= 5
    assert counts["multi_hop"] >= 2
    covered = {source for item in golden for source in item.expected_sources}
    assert covered == {p.name for p in settings.policies_dir.glob("*.md")}


def _item(**overrides) -> GoldenItem:
    data = {
        "id": "x-01",
        "category": "fact",
        "question": "What is the SWIFT fee?",
        "expected_answer": "AED 30 per transfer.",
        "expected_sources": ["fees-and-charges.md"],
        "must_include": ["AED 30"],
        "should_refuse": False,
    }
    return GoldenItem(**{**data, **overrides})


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"category": "trivia"}, "unknown category"),
        ({"expected_sources": ["missing.md"]}, "does not exist"),
        ({"expected_sources": []}, "needs at least one expected source"),
        ({"must_include": ["AED 99"], "expected_answer": "AED 99"}, "not in the expected sources"),
        ({"must_include": ["AED 30"], "expected_answer": "Thirty dirhams."}, "missing from expected_answer"),
        ({"should_refuse": True}, "refusal item cannot have"),
        ({"question": "  "}, "must not be empty"),
    ],
)
def test_validate_catches_broken_items(overrides, problem):
    problems = validate([_item(**overrides)], settings.policies_dir)
    assert any(problem in p for p in problems), problems


def test_validate_catches_duplicate_ids():
    problems = validate([_item(), _item()], settings.policies_dir)
    assert any("duplicate id" in p for p in problems)


def test_load_golden_reports_the_bad_line(tmp_path):
    path = tmp_path / "bad.jsonl"
    good = json.dumps({"id": "a", "category": "fact", "question": "q", "expected_answer": "a"})
    path.write_text(f"{good}\n{{not json}}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.jsonl:2"):
        load_golden(path)


# --- F6: held-out item format (any-of terms, must_not_include, bucket names) ---


def _write(tmp_path, *rows):
    path = tmp_path / "set.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_old_format_row_loads_with_no_forbidden_terms(tmp_path):
    row = {"id": "a", "category": "fact", "question": "q", "expected_answer": "a"}
    [item] = load_golden(_write(tmp_path, row))
    assert item.must_not_include == []


def test_held_out_format_row_loads_and_validates(tmp_path):
    row = {
        "id": "h-01",
        "category": "side_effect",
        "question": "How much is a SWIFT transfer?",
        "expected_answer": "AED 30 per transfer.",
        "expected_sources": ["fees-and-charges.md"],
        "must_include": [["AED 30", "30 AED"]],
        "must_not_include": ["free of charge"],
        "should_refuse": False,
    }
    items = load_golden(_write(tmp_path, row))
    assert validate(items, settings.policies_dir) == []


@pytest.mark.parametrize("category", sorted(HELDOUT_CATEGORIES))
def test_held_out_categories_are_accepted(category):
    assert not any(
        "unknown category" in p for p in validate([_item(category=category)], settings.policies_dir)
    )


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"must_include": [[]]}, "must_include entry"),
        ({"must_include": [["AED 30", 7]]}, "must_include entry"),
        ({"must_include": [""]}, "must_include entry"),
        ({"must_not_include": ["per transfer"]}, "is in expected_answer"),
        ({"must_not_include": [""]}, "must_not_include"),
        ({"must_not_include": ["AED 30"]}, "is in expected_answer"),
        ({"must_include": [["AED 99", "AED 98"]]}, "missing from expected_answer"),
    ],
)
def test_validate_catches_bad_f6_fields(overrides, problem):
    problems = validate([_item(**overrides)], settings.policies_dir)
    assert any(problem in p for p in problems), problems


def test_variant_list_needs_only_one_variant_in_answer_and_sources():
    # "AED 30" is in the answer and the fees file; "thirty dirhams" is in neither.
    item = _item(must_include=[["AED 30", "thirty dirhams"]])
    assert validate([item], settings.policies_dir) == []


def test_refusal_item_may_carry_forbidden_terms():
    item = _item(
        should_refuse=True, expected_sources=[], must_include=[], must_not_include=["your balance is"]
    )
    assert validate([item], settings.policies_dir) == []


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"must_not_include": "per transfer"}, "must_not_include must be a list"),
        ({"must_include": [["AED 30", "30 AED"]], "must_not_include": ["30 AED"]}, "is also required"),
        ({"id": ""}, "id must not be empty"),
    ],
)
def test_validate_catches_more_f6_problems(overrides, problem):
    problems = validate([_item(**overrides)], settings.policies_dir)
    assert any(problem in p for p in problems), problems
