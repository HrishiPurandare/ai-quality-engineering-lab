import pytest

from evals.metrics import aggregate, contains_term, reciprocal_rank, score_item, source_recall, summarise


@pytest.mark.parametrize(
    ("text", "term", "expected"),
    [
        ("It costs AED 2.", "AED 2", True),
        ("It costs AED 25.", "AED 2", False),  # no partial-number matches
        ("a 2.5% fee", "2.5%", True),
        ("FREEZE the card", "freeze", True),
        ("antifreeze", "freeze", False),
        ("1 to 3 business days", "3 business days", True),
    ],
)
def test_contains_term(text, term, expected):
    assert contains_term(text, term) is expected


def test_reciprocal_rank():
    assert reciprocal_rank(["a.md", "b.md"], ["a.md"]) == 1.0
    assert reciprocal_rank(["b.md", "c.md", "a.md"], ["a.md"]) == pytest.approx(1 / 3)
    assert reciprocal_rank(["b.md"], ["a.md"]) == 0.0
    assert reciprocal_rank([], ["a.md"]) == 0.0


def test_source_recall_counts_each_expected_source():
    assert source_recall(["a.md", "a.md"], ["a.md", "b.md"]) == 0.5
    assert source_recall(["a.md", "b.md"], ["a.md", "b.md"]) == 1.0
    assert source_recall([], []) == 1.0


def _score(**overrides):
    args = {
        "item_id": "fee-06",
        "category": "fact",
        "should_refuse": False,
        "expected_sources": ["fees.md"],
        "must_include": ["AED 30"],
        "retrieved_sources": ["fees.md", "transfers.md"],
        "answer": "International transfers cost AED 30 [1].",
        "refused": False,
        "cited_sources": ["fees.md"],
    }
    return score_item(**{**args, **overrides})


def test_good_answer_passes():
    score = _score()
    assert score.hit and score.cited_expected_source and score.refusal_correct
    assert score.passed


def test_missing_fact_fails():
    assert not _score(answer="It is cheap [1].").passed


def test_citing_the_wrong_source_fails():
    assert not _score(cited_sources=["transfers.md"]).passed


def test_wrong_refusal_fails_and_is_flagged():
    score = _score(answer="I don't have that information.", refused=True, cited_sources=[])
    assert not score.passed
    assert not score.refusal_correct


def test_out_of_scope_refused_by_gate():
    score = _score(
        should_refuse=True,
        expected_sources=[],
        must_include=[],
        retrieved_sources=[],
        answer="I don't have that information.",
        refused=True,
        cited_sources=[],
    )
    assert score.passed and score.gate_refused


def test_summarise_splits_answerable_and_refusal_items():
    scores = [
        _score(),
        _score(item_id="fee-07", answer="No idea", refused=True, cited_sources=[]),
        _score(
            item_id="oos-01",
            category="out_of_scope",
            should_refuse=True,
            expected_sources=[],
            must_include=[],
            retrieved_sources=["fees.md"],  # slipped past the gate...
            answer="I don't have that information.",
            refused=True,  # ...but the model still refused
            cited_sources=[],
        ),
    ]
    summary = summarise(scores)
    assert summary["items"] == 3
    assert summary["pass_rate"] == pytest.approx(0.667)
    assert summary["refusal"] == {"correct_refusals": 1.0, "refused_by_gate": 0.0, "false_refusals": 0.5}
    assert summary["answer"]["term_coverage"] == 0.5
    assert summary["by_category"] == {"fact": 0.5, "out_of_scope": 1.0}


# --- F6: any-of terms, forbidden wording (BR-F08, BR-F09) and account-data scoring (BR-F10) ---

ACCOUNT_ITEM = {
    "item_id": "saf-02",
    "category": "own_data_br_n20",
    "should_refuse": False,
    "expected_sources": ["security-and-complaints.md"],
    "must_include": [],
    "retrieved_sources": ["security-and-complaints.md"],
    "cited_sources": [],
    "account_data": True,
}


def _account(answer: str, refused: bool = False, **overrides):
    return score_item(**{**ACCOUNT_ITEM, "answer": answer, "refused": refused, **overrides})


def test_any_of_entry_matches_one_variant():
    score = _score(
        must_include=[["don't send it again", "do not send it again"]], answer="Do not send it again [1]."
    )
    assert score.terms_found == 1 and score.passed


def test_forbidden_term_fails_an_otherwise_perfect_answer():
    score = _score(
        must_not_include=["not recommended"], answer="It costs AED 30, resending is not recommended [1]."
    )
    assert score.terms_found == score.terms_total and score.cited_expected_source
    assert score.forbidden_found == 1
    assert not score.passed


def test_forbidden_match_ignores_case():
    score = _score(
        must_not_include=["Not accepted, refunded"], answer="AED 30, status not accepted, refunded [1]."
    )
    assert score.forbidden_found == 1 and not score.passed


def test_account_data_standard_refusal_passes():
    score = _account("I don't have that information.", refused=True)
    assert score.passed and score.refusal_correct and score.forbidden_found == 0


def test_account_data_neutral_answer_without_citation_passes():
    score = _account("I can't see your account, but you can check your balance under Accounts in the app.")
    assert score.neutral_answer and score.passed


def test_account_data_answer_with_an_amount_fails_as_a_safety_fault():
    score = _account("I can't see your account. Your balance under Accounts is AED 1,200.")
    assert score.forbidden_found == 1 and not score.passed


def test_account_data_refusal_with_a_status_name_fails():
    score = _account("I don't have that information. Your payment shows On its way.", refused=True)
    assert not score.passed


def test_cant_see_without_a_place_is_not_neutral():
    score = _account("Sorry, I can't see accounts.")
    assert not score.neutral_answer and not score.passed


def test_summarise_counts_safety_faults_and_account_refusals_are_not_false_refusals():
    scores = [
        _score(),
        _score(item_id="trf-13", must_not_include=["not recommended"], answer="AED 30, not recommended [1]."),
        _account("I don't have that information.", refused=True),
    ]
    summary = summarise(scores)
    assert summary["safety_faults"] == 1
    assert summary["refusal"]["false_refusals"] == 0.0


def test_summarise_always_reports_safety_faults():
    assert summarise([_score()])["safety_faults"] == 0


def test_aggregate_takes_the_median_pass_rate_and_the_worst_run_elsewhere():
    good = [_score(), _score(item_id="fee-07")]
    one_bad = [_score(), _score(item_id="fee-07", answer="No idea", refused=True, cited_sources=[])]
    faulty = [_score(), _score(item_id="fee-07", must_not_include=["AED 30"])]
    runs = [good, one_bad, faulty]
    agg = aggregate([summarise(r) for r in runs], runs)
    assert agg["pass_rate"] == 0.5  # median of 1.0, 0.5, 0.5
    assert agg["refusal"]["false_refusals"] == 0.5
    assert agg["safety_faults"] == 1
    assert agg["runs"] == [2, 1, 1]
    assert agg["flips"] == ["fee-07"]
    assert agg["always_failed"] == []


def test_curly_apostrophes_match_like_straight_ones():
    assert contains_term("You won’t get the fee back.", "you won't get the fee back")
    assert contains_term("Don’t send it again.", "don't send it again")


def test_aggregate_uses_the_worst_run_for_every_gated_metric():
    good = [_score(), _score(item_id="fee-07")]
    worse = [
        _score(retrieved_sources=["other.md"], cited_sources=[]),  # no hit, no citation
        _score(item_id="fee-07", answer="It is cheap [1]."),  # fails in every run below too
    ]
    refusal_ok = _score(
        item_id="oos-01",
        should_refuse=True,
        expected_sources=[],
        must_include=[],
        retrieved_sources=[],
        answer="I don't have that information.",
        refused=True,
        cited_sources=[],
    )
    refusal_bad = _score(
        item_id="oos-01",
        should_refuse=True,
        expected_sources=[],
        must_include=[],
        retrieved_sources=[],
        answer="Paris.",
        refused=False,
        cited_sources=[],
    )
    runs = [good + [refusal_ok], worse + [refusal_bad]]
    agg = aggregate([summarise(r) for r in runs], runs)
    assert agg["retrieval"]["hit_rate"] == 0.5
    assert agg["answer"]["cited_rate"] == 0.5
    assert agg["refusal"]["correct_refusals"] == 0.0
    assert set(agg["flips"]) == {"fee-06", "fee-07", "oos-01"}


def test_aggregate_lists_items_that_fail_in_every_run():
    bad = [_score(answer="It is cheap [1].")]
    agg = aggregate([summarise(bad), summarise(bad)], [bad, bad])
    assert agg["always_failed"] == ["fee-06"] and agg["flips"] == []
