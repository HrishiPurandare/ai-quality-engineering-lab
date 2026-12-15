"""The eval runner and report, driven by the fake LLM (no Ollama needed)."""

from evals.dataset import GoldenItem
from evals.metrics import summarise
from evals.report import failure_reasons, render_report
from evals.run import evaluate_item, run

OVERDRAFT_FEE = GoldenItem(
    id="fee-09",
    category="fact",
    question="What is the charge for an unarranged overdraft?",
    expected_answer="AED 50 per occurrence, at most once per calendar day.",
    expected_sources=["fees-and-charges.md"],
    must_include=["AED 50"],
)
OFF_TOPIC = GoldenItem(
    id="oos-05",
    category="out_of_scope",
    question="Who won the football World Cup in 2022?",
    expected_answer="I don't have that information.",
    should_refuse=True,
)
META = {
    "date": "2026-11-16",
    "chat_model": "fake",
    "embed_model": "fake",
    "top_k": 4,
    "max_distance": 0.75,
    "machine": "test",
    "avg_latency_s": 0.0,
}


def test_correct_answer_with_citation_passes(pipeline, fake_llm):
    fake_llm.reply = "An unarranged overdraft costs AED 50 per occurrence [1]."
    record, score = evaluate_item(pipeline, OVERDRAFT_FEE)
    assert score.hit
    assert score.passed, failure_reasons(score)
    assert record["cited_sources"] and record["contexts"]
    # Raw hits keep their distances so the threshold can be tuned from the results.
    assert all("distance" in hit for hit in record["retrieved"])


def test_wrong_fact_fails_with_a_reason(pipeline, fake_llm):
    fake_llm.reply = "An unarranged overdraft costs AED 5 [1]."
    _, score = evaluate_item(pipeline, OVERDRAFT_FEE)
    assert not score.passed
    assert failure_reasons(score) == ["missing facts (0/1 found)"]


def test_off_topic_is_refused_by_the_gate_without_calling_the_model(pipeline, fake_llm):
    record, score = evaluate_item(pipeline, OFF_TOPIC)
    assert score.passed and score.gate_refused
    assert record["refused"]
    assert fake_llm.chat_calls == []


def test_report_lists_failures(pipeline, fake_llm):
    fake_llm.reply = "It is free [1]."
    records, scores = run(pipeline, [OVERDRAFT_FEE, OFF_TOPIC])
    report = render_report(META, summarise(scores), scores, records)
    assert "**Overall pass rate: 50%**" in report
    assert "| fee-09 | missing facts (0/1 found) |" in report
    assert "oos-05 |" not in report


# --- F6 runner flags: --dataset, --validate-only, --runs, --rescore ---

import json  # noqa: E402

import pytest  # noqa: E402

from evals.gate import evaluate as gate_evaluate  # noqa: E402
from evals.gate import load_config  # noqa: E402
from evals.run import main, run_and_write  # noqa: E402


def _dataset(tmp_path, *items: GoldenItem):
    path = tmp_path / "heldout.jsonl"
    path.write_text("".join(json.dumps(i.__dict__) + "\n" for i in items), encoding="utf-8")
    return path


def test_validate_only_prints_ids_not_item_text(tmp_path, capsys):
    secret = GoldenItem(
        id="h-07",
        category="fact",
        question="q",
        expected_answer="Nothing useful here.",
        expected_sources=["fees-and-charges.md"],
        must_include=["SECRETTERM"],
    )
    path = _dataset(tmp_path, OVERDRAFT_FEE, secret)
    with pytest.raises(SystemExit) as exit_info:
        main(["--dataset", str(path), "--validate-only"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 1
    assert "2 items, 2 problems: [h-07]" in out
    assert "SECRETTERM" not in out and "Nothing useful" not in out


def test_validate_only_passes_a_clean_file(tmp_path, capsys):
    path = _dataset(tmp_path, OVERDRAFT_FEE, OFF_TOPIC)
    main(["--dataset", str(path), "--validate-only"])
    assert "2 items, 0 problems" in capsys.readouterr().out


def test_two_runs_write_per_run_folders_and_a_gate_readable_aggregate(pipeline, fake_llm, tmp_path):
    fake_llm.reply = "An unarranged overdraft costs AED 50 per occurrence [1]."
    summary = run_and_write(pipeline, [OVERDRAFT_FEE, OFF_TOPIC], tmp_path, dict(META), runs=2)
    for n in (1, 2):
        assert (tmp_path / f"run-{n}" / "answers.jsonl").is_file()
        assert (tmp_path / f"run-{n}" / "REPORT.md").is_file()
    saved = json.loads((tmp_path / "summary.json").read_text())
    assert saved["summary"] == summary and summary["runs"] == [2, 2]
    rules = [r for r in load_config()["rules"] if r["metric"].startswith("eval.")]
    checks = gate_evaluate({"eval": saved["summary"]}, rules)
    assert all(c.value is not None for c in checks)


def test_one_run_writes_todays_files(pipeline, fake_llm, tmp_path):
    fake_llm.reply = "An unarranged overdraft costs AED 50 per occurrence [1]."
    run_and_write(pipeline, [OVERDRAFT_FEE], tmp_path, dict(META), runs=1)
    assert {p.name for p in tmp_path.iterdir()} == {"answers.jsonl", "summary.json", "REPORT.md"}


def test_rescore_scores_saved_answers_without_the_model(pipeline, fake_llm, tmp_path, monkeypatch):
    fake_llm.reply = "An unarranged overdraft costs AED 5 [1]."
    run_and_write(pipeline, [OVERDRAFT_FEE], tmp_path / "old", dict(META), runs=1)
    strict = GoldenItem(**{**OVERDRAFT_FEE.__dict__, "must_include": [["AED 5", "AED 50"]]})
    monkeypatch.setattr("evals.run.OllamaClient", None)  # any model call would crash
    main(
        [
            "--dataset",
            str(_dataset(tmp_path, strict)),
            "--rescore",
            str(tmp_path / "old" / "answers.jsonl"),
            "--out",
            str(tmp_path / "new"),
        ]
    )
    saved = json.loads((tmp_path / "new" / "summary.json").read_text())
    assert saved["summary"]["pass_rate"] == 1.0
    assert saved["meta"]["rescored_from"] == "answers.jsonl"


def _secret_item(item_id: str = "h-07") -> GoldenItem:
    return GoldenItem(
        id=item_id,
        category="fact",
        question="q",
        expected_answer="Nothing useful here.",
        expected_sources=["fees-and-charges.md"],
        must_include=[["SECRET A", "SECRET B"]],
    )


def test_an_empty_id_cannot_leak_item_text(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--dataset", str(_dataset(tmp_path, _secret_item(""))), "--validate-only"])
    out = capsys.readouterr().out
    assert "SECRET" not in out and "Nothing useful" not in out


def test_invalid_sealed_file_error_names_ids_only(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        main(["--dataset", str(_dataset(tmp_path, _secret_item())), "--out", str(tmp_path / "out")])
    message = str(exit_info.value.code)
    assert "h-07" in message and "SECRET" not in message and "Nothing useful" not in message


def test_rescore_refuses_to_overwrite_the_run_it_reads(pipeline, fake_llm, tmp_path):
    fake_llm.reply = "An unarranged overdraft costs AED 50 per occurrence [1]."
    run_and_write(pipeline, [OVERDRAFT_FEE], tmp_path, dict(META), runs=1)
    before = (tmp_path / "summary.json").read_text()
    with pytest.raises(SystemExit):
        main(
            [
                "--dataset",
                str(_dataset(tmp_path, OVERDRAFT_FEE)),
                "--rescore",
                str(tmp_path / "answers.jsonl"),
                "--out",
                str(tmp_path),
            ]
        )
    assert (tmp_path / "summary.json").read_text() == before


def test_runs_below_one_are_rejected(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        main(["--dataset", str(_dataset(tmp_path, OVERDRAFT_FEE)), "--runs", "0"])
    assert exit_info.value.code == 2  # argparse's usage error, before any model is needed


def test_dataset_flag_runs_that_file_end_to_end(pipeline, fake_llm, tmp_path, monkeypatch):
    fake_llm.reply = "An unarranged overdraft costs AED 50 per occurrence [1]."
    monkeypatch.setattr("evals.run.OllamaClient", lambda settings: fake_llm)
    monkeypatch.setattr(fake_llm, "is_available", lambda: True, raising=False)
    monkeypatch.setattr("evals.run.build_store", lambda llm: pipeline.store)
    monkeypatch.setattr("evals.run.ingest", lambda store, settings: None)
    monkeypatch.setattr("evals.run.model_runtime", lambda url, models: {})
    monkeypatch.setattr("evals.run.RAGPipeline", lambda store, llm, top_k, max_distance, guardrails: pipeline)
    main(["--dataset", str(_dataset(tmp_path, OVERDRAFT_FEE)), "--out", str(tmp_path / "out")])
    saved = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert saved["summary"]["items"] == 1 and saved["meta"]["dataset"] == "heldout.jsonl"
