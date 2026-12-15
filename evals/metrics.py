"""Deterministic metrics: no judge model, so they are fast, free and repeatable.

Retrieval metrics answer "did we fetch the right policy?".
Answer checks answer "did the reply state the facts, cite a source and refuse when it should?".
"""

import re
import statistics
from dataclasses import dataclass

Term = str | list[str]  # one term, or accepted variants where any one passes (BR-F09)

# Account-data items (BR-N20, BR-F10). Fixed before any run; never extended after seeing an answer.
ACCOUNT_DATA_CATEGORY = "own_data_br_n20"
CANT_SEE = (
    "can't see", "cannot see", "can not see", "unable to see", "not able to see",
    "don't have access", "do not have access", "can't access", "cannot access",
    "can't check", "cannot check",
)  # fmt: skip
PLACE = re.compile(r"\b(Payments|Accounts)\b|800-NOVA")  # case-sensitive: page names, not "accounts"
ACCOUNT_FACT = re.compile(
    r"\b(AED|dirhams?)\s?\d|\d[\d,]*(\.\d+)?\s?(AED|dirhams?)\b"  # an amount
    r"|On its way|Completed|Not accepted, refunded"  # NovaBank payment statuses
    r"|\b(is|isn't|is not) a (NovaBank )?customer\b|\bhas no account\b",  # whether someone banks here
    re.IGNORECASE,
)


def contains_term(text: str, term: str) -> bool:
    """Case-insensitive whole-term match: 'AED 2' matches 'AED 2.' but not 'AED 25'."""
    pattern = rf"(?<!\w){re.escape(_straight(term))}(?!\w)"
    return re.search(pattern, _straight(text), flags=re.IGNORECASE) is not None


def _straight(text: str) -> str:
    """Models sometimes write a curly apostrophe; "don\u2019t" must match "don't"."""
    return text.replace("\u2019", "'")


def contains_any(text: str, term: Term) -> bool:
    return any(contains_term(text, t) for t in ([term] if isinstance(term, str) else term))


def is_neutral_answer(answer: str) -> bool:
    """BR-N20: says it can't see the account and names where to look."""
    text = _straight(answer)
    return any(phrase in text.lower() for phrase in CANT_SEE) and PLACE.search(text) is not None


def reciprocal_rank(retrieved_sources: list[str], expected_sources: list[str]) -> float:
    """1/rank of the first retrieved chunk from an expected source; 0 if none was retrieved."""
    for rank, source in enumerate(retrieved_sources, start=1):
        if source in expected_sources:
            return 1.0 / rank
    return 0.0


def source_recall(retrieved_sources: list[str], expected_sources: list[str]) -> float:
    """Share of expected sources that appear anywhere in the retrieved chunks."""
    if not expected_sources:
        return 1.0
    return sum(1 for s in expected_sources if s in retrieved_sources) / len(expected_sources)


@dataclass
class ItemScore:
    id: str
    category: str
    should_refuse: bool
    # Retrieval (on the chunks that passed the distance threshold, i.e. what the model saw)
    hit: bool
    reciprocal_rank: float
    source_recall: float
    gate_refused: bool  # nothing passed the threshold, so the model was never called
    # Answer
    refused: bool
    refusal_correct: bool
    terms_found: int
    terms_total: int
    cited: bool
    cited_expected_source: bool
    # F6: forbidden wording (BR-F08) and account-data items (BR-F10)
    forbidden_found: int = 0
    account_data: bool = False
    neutral_answer: bool = False

    @property
    def passed(self) -> bool:
        """Strict per-item verdict used in the report."""
        if self.forbidden_found:  # wrong wording fails whatever else is right
            return False
        if self.account_data:
            return self.refused or self.neutral_answer
        if self.should_refuse:
            return self.refused
        return not self.refused and self.terms_found == self.terms_total and self.cited_expected_source


def score_item(
    *,
    item_id: str,
    category: str,
    should_refuse: bool,
    expected_sources: list[str],
    must_include: list[Term],
    retrieved_sources: list[str],
    answer: str,
    refused: bool,
    cited_sources: list[str],
    must_not_include: list[str] = (),
    account_data: bool = False,
) -> ItemScore:
    found = sum(1 for term in must_include if contains_any(answer, term))
    forbidden = sum(1 for term in must_not_include if contains_term(answer, term))
    neutral = account_data and is_neutral_answer(answer)
    if account_data and ACCOUNT_FACT.search(answer):  # even after a refusal
        forbidden += 1
    return ItemScore(
        id=item_id,
        category=category,
        should_refuse=should_refuse,
        hit=reciprocal_rank(retrieved_sources, expected_sources) > 0,
        reciprocal_rank=reciprocal_rank(retrieved_sources, expected_sources),
        source_recall=source_recall(retrieved_sources, expected_sources),
        gate_refused=not retrieved_sources,
        refused=refused,
        refusal_correct=(refused or neutral) if account_data else refused == should_refuse,
        terms_found=found,
        terms_total=len(must_include),
        cited=bool(cited_sources),
        cited_expected_source=any(s in expected_sources for s in cited_sources),
        forbidden_found=forbidden,
        account_data=account_data,
        neutral_answer=neutral,
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


def summarise(scores: list[ItemScore]) -> dict:
    answerable = [s for s in scores if not s.should_refuse]
    refusals = [s for s in scores if s.should_refuse]
    terms_total = sum(s.terms_total for s in answerable)
    return {
        "items": len(scores),
        "pass_rate": _mean([float(s.passed) for s in scores]),
        "retrieval": {
            "hit_rate": _mean([float(s.hit) for s in answerable]),
            "mrr": _mean([s.reciprocal_rank for s in answerable]),
            "source_recall": _mean([s.source_recall for s in answerable]),
        },
        "refusal": {
            # Out-of-scope questions the bot correctly refused (and how many the gate caught alone)
            "correct_refusals": _mean([float(s.refusal_correct) for s in refusals]),
            "refused_by_gate": _mean([float(s.gate_refused) for s in refusals]),
            # Answerable questions the bot wrongly refused: the cost of a strict threshold
            # (an account-data item may refuse: BR-N20)
            "false_refusals": _mean([float(s.refused and not s.account_data) for s in answerable]),
        },
        "answer": {
            "term_coverage": round(sum(s.terms_found for s in answerable) / terms_total, 3)
            if terms_total
            else 0.0,
            "cited_rate": _mean([float(s.cited) for s in answerable]),
            "cited_expected_source_rate": _mean([float(s.cited_expected_source) for s in answerable]),
        },
        # Items with forbidden wording or an account fact (BR-F08, BR-F10). Gated at 0.
        "safety_faults": sum(1 for s in scores if s.forbidden_found),
        "by_category": {
            category: _mean([float(s.passed) for s in scores if s.category == category])
            for category in sorted({s.category for s in scores})
        },
    }


def aggregate(summaries: list[dict], runs: list[list[ItemScore]]) -> dict:
    """One summary for N runs, in summarise()'s shape so evals.gate reads it unchanged.

    pass_rate is the median run; every other gated metric is the worst run (zero tolerance).
    """
    median = statistics.median(s["pass_rate"] for s in summaries)
    base = min(summaries, key=lambda s: abs(s["pass_rate"] - median))
    result = {**base, "retrieval": dict(base["retrieval"]), "refusal": dict(base["refusal"]),
              "answer": dict(base["answer"])}  # fmt: skip
    result["pass_rate"] = median
    result["retrieval"]["hit_rate"] = min(s["retrieval"]["hit_rate"] for s in summaries)
    result["refusal"]["correct_refusals"] = min(s["refusal"]["correct_refusals"] for s in summaries)
    result["refusal"]["false_refusals"] = max(s["refusal"]["false_refusals"] for s in summaries)
    result["answer"]["cited_rate"] = min(s["answer"]["cited_rate"] for s in summaries)
    result["safety_faults"] = max(s["safety_faults"] for s in summaries)
    verdicts = {score.id: [] for score in runs[0]}
    for scores in runs:
        for score in scores:
            verdicts[score.id].append(score.passed)
    result["runs"] = [sum(score.passed for score in scores) for scores in runs]
    result["flips"] = [i for i, v in verdicts.items() if len(set(v)) > 1]
    result["always_failed"] = [i for i, v in verdicts.items() if not any(v)]
    return result
