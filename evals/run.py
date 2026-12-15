"""Run the golden dataset through the real assistant and score it (no judge model needed).

Usage:
    python -m evals.run               # all items, ~8 s per answer on an M1 with llama3.2:3b
    python -m evals.run --limit 5     # quick check
    python -m evals.run --runs 3      # 3 passes: run-1..3/ plus an aggregate summary.json for the gate
    python -m evals.run --dataset PATH --validate-only   # check another item file; prints item ids only
    python -m evals.run --rescore evals/results/answers.jsonl --out DIR   # re-score saved answers, no model

Writes to evals/results/: answers.jsonl (raw answers, reused by the judge), summary.json, REPORT.md
"""

import argparse
import json
import platform
import re
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

from app.config import settings
from app.ingest import build_store, ingest
from app.llm import OllamaClient
from app.rag import RAGPipeline
from evals.dataset import GOLDEN_PATH, GoldenItem, load_golden, validate
from evals.gate import load_config
from evals.metrics import ACCOUNT_DATA_CATEGORY, ItemScore, aggregate, score_item, summarise
from evals.report import render_report
from evals.trend import _blob_id, inputs_fingerprint, model_runtime

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def evaluate_item(pipeline: RAGPipeline, item: GoldenItem) -> tuple[dict, ItemScore]:
    """Ask one golden question and score it. Returns the raw record and its score."""
    # All top-k hits with distances (for threshold tuning), then the ones the model actually sees.
    raw_hits = pipeline.store.search(item.question, pipeline.top_k)
    kept = [h for h in raw_hits if h.distance <= pipeline.max_distance]

    started = time.perf_counter()
    answer = pipeline.ask(item.question)
    latency = round(time.perf_counter() - started, 2)

    cited_sources = [c.source for c in answer.citations]
    score = _score(item, [h.source for h in kept], answer.answer, answer.refused, cited_sources)
    record = {
        "id": item.id,
        "category": item.category,
        "question": item.question,
        "expected_answer": item.expected_answer,
        "should_refuse": item.should_refuse,
        "answer": answer.answer,
        "refused": answer.refused,
        "cited_sources": cited_sources,
        "contexts": answer.contexts,
        "retrieved": [
            {"source": h.source, "section": h.section, "distance": round(h.distance, 3)} for h in raw_hits
        ],
        "guardrails": answer.guardrails,
        "latency_s": latency,
        "passed": score.passed,
    }
    return record, score


def _score(item: GoldenItem, retrieved: list[str], answer: str, refused: bool, cited: list[str]) -> ItemScore:
    return score_item(
        item_id=item.id,
        category=item.category,
        should_refuse=item.should_refuse,
        expected_sources=item.expected_sources,
        must_include=item.must_include,
        retrieved_sources=retrieved,
        answer=answer,
        refused=refused,
        cited_sources=cited,
        must_not_include=item.must_not_include,
        account_data=item.category == ACCOUNT_DATA_CATEGORY,
    )


def rescore(records: list[dict], items: list[GoldenItem], max_distance: float) -> list[ItemScore]:
    """Score saved answers again under the current rules and items. No model is called."""
    by_id = {item.id: item for item in items}
    scores = []
    for record in records:
        if record["id"] not in by_id:
            raise SystemExit(f"answer {record['id']} has no item in the dataset")
        kept = [h["source"] for h in record["retrieved"] if h["distance"] <= max_distance]
        score = _score(
            by_id[record["id"]], kept, record["answer"], record["refused"], record["cited_sources"]
        )
        record["passed"] = score.passed
        scores.append(score)
    return scores


def validation_summary(items: list[GoldenItem], problems: list[str]) -> str:
    """Counts and item ids only, so a sealed set's text never reaches the screen."""
    # Every problem starts with "[<id>]"; [^\]]* stops at the first "]" even for an empty id.
    ids = sorted({m.group(1) or "(empty id)" for p in problems if (m := re.match(r"\[([^\]]*)\]", p))})
    return f"{len(items)} items, {len(problems)} problems" + (f": [{', '.join(ids)}]" if ids else "")


def write_results(out: Path, meta: dict, summary: dict, scores: list[ItemScore], records: list[dict]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "answers.jsonl").open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(
        json.dumps({"meta": meta, "summary": summary, "scores": [asdict(s) for s in scores]}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    (out / "REPORT.md").write_text(render_report(meta, summary, scores, records), encoding="utf-8")


def _avg_latency(records: list[dict]) -> float:
    return round(sum(r.get("latency_s", 0) for r in records) / len(records), 2) if records else 0.0


def run_and_write(
    pipeline: RAGPipeline, items: list[GoldenItem], out: Path, meta: dict, runs: int = 1
) -> dict:
    """One run writes today's three files. N runs write run-1..N/ and an aggregate summary.json."""
    if runs == 1:
        records, scores = run(pipeline, items)
        summary = summarise(scores)
        write_results(out, {**meta, "avg_latency_s": _avg_latency(records)}, summary, scores, records)
        return summary
    summaries, all_scores, latencies = [], [], []
    for n in range(1, runs + 1):
        print(f"\n-- run {n}/{runs}")
        records, scores = run(pipeline, items)
        summaries.append(summarise(scores))
        all_scores.append(scores)
        latencies.append(_avg_latency(records))
        write_results(
            out / f"run-{n}",
            {**meta, "run": n, "avg_latency_s": latencies[-1]},
            summaries[-1],
            scores,
            records,
        )
    summary = aggregate(summaries, all_scores)
    agg_meta = {**meta, "runs": runs, "avg_latency_s": max(latencies)}
    (out / "summary.json").write_text(
        json.dumps({"meta": agg_meta, "summary": summary}, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def run(pipeline: RAGPipeline, items: list[GoldenItem]) -> tuple[list[dict], list[ItemScore]]:
    records, scores = [], []
    for n, item in enumerate(items, start=1):
        record, score = evaluate_item(pipeline, item)
        records.append(record)
        scores.append(score)
        verdict = "PASS" if score.passed else "FAIL"
        print(f"[{n:>2}/{len(items)}] {verdict} {item.id:<8} {record['latency_s']:>5}s  {item.question}")
    return records, scores


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--limit", type=int, help="only run the first N items")
    parser.add_argument(
        "--smoke", action="store_true", help="only the smoke items in evals/quality_gate.json"
    )
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    parser.add_argument("--guardrails", choices=["on", "off"], default="on" if settings.guardrails else "off")
    parser.add_argument(
        "--dataset", type=Path, default=GOLDEN_PATH, help="item file (default: the golden set)"
    )
    parser.add_argument(
        "--runs", type=int, default=1, help="passes over the items (aggregate: median pass rate)"
    )
    parser.add_argument("--validate-only", action="store_true", help="check the item file and stop; no model")
    parser.add_argument(
        "--rescore", type=Path, metavar="ANSWERS", help="score a saved answers.jsonl; no model"
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be 1 or more")
    if args.rescore and args.out.resolve() == args.rescore.resolve().parent:
        parser.error("--rescore needs an --out folder other than the one holding the answers it reads")

    items = load_golden(args.dataset)
    problems = validate(items, settings.policies_dir)
    if args.validate_only:
        print(validation_summary(items, problems))
        if problems:
            raise SystemExit(1)
        return
    if problems:
        # Full text for the golden set; item ids only for any other file (it may be sealed).
        detail = (
            "\n".join(problems)
            if args.dataset.resolve() == GOLDEN_PATH
            else validation_summary(items, problems)
        )
        raise SystemExit(f"{args.dataset.name} is invalid:\n{detail}")
    if args.smoke:
        smoke_ids = set(load_config()["smoke_ids"])
        items = [item for item in items if item.id in smoke_ids]
    items = items[: args.limit] if args.limit else items

    meta = {
        "date": date.today().isoformat(),
        "chat_model": settings.chat_model,
        "embed_model": settings.embed_model,
        "top_k": settings.top_k,
        "max_distance": settings.max_distance,
        "guardrails": args.guardrails,
        "chunk_size": settings.chunk_size,
        "machine": f"{platform.system()} {platform.machine()}",
        # The file's name and content id, never its local path.
        "dataset": args.dataset.name,
        "dataset_blob": _blob_id(args.dataset.read_bytes()),
        "inputs": inputs_fingerprint(),
    }

    if args.rescore:
        records = [json.loads(line) for line in args.rescore.open(encoding="utf-8") if line.strip()]
        scores = rescore(records, items, settings.max_distance)
        summary = summarise(scores)
        meta |= {"rescored_from": args.rescore.name, "avg_latency_s": _avg_latency(records)}
        write_results(args.out, meta, summary, scores, records)
        print(f"rescored {len(scores)} answers · pass rate {summary['pass_rate']:.0%} · "
              f"safety faults {summary['safety_faults']} · report: {args.out / 'REPORT.md'}")  # fmt: skip
        return

    llm = OllamaClient(settings)
    if not llm.is_available():
        raise SystemExit(f"Ollama is not reachable at {settings.ollama_url}. Start it with: ollama serve")
    meta["runtime"] = model_runtime(settings.ollama_url, [settings.chat_model, settings.embed_model])
    store = build_store(llm)
    ingest(store, settings)  # always evaluate against a fresh index of the current documents
    pipeline = RAGPipeline(store, llm, settings.top_k, settings.max_distance, args.guardrails == "on")

    summary = run_and_write(pipeline, items, args.out, meta, args.runs)
    if args.runs == 1:
        print(f"\npass rate {summary['pass_rate']:.0%} · report: {args.out / 'REPORT.md'}")
    else:
        print(
            f"\nmedian pass rate {summary['pass_rate']:.0%} · passes per run {summary['runs']} · "
            f"safety faults {summary['safety_faults']} · flips {summary['flips']} · "
            f"{args.out / 'summary.json'}"
        )


if __name__ == "__main__":
    main()
