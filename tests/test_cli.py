import io
import json
import runpy
import sys

import pytest

from staleguard import cli, pipeline
from staleguard.models import (Category, CheckReport, Claim, ClaimResult, Evidence,
                               ScoreBreakdown, Verdict)

BREAKDOWN = ScoreBreakdown(prior_risk=0.5, verdict_score=0.5, evidence_recency=0.5,
                           source_agreement=0.5, confidence=0.5)
STATS = {"claims": 2, "searches": 3, "llm_calls": 4, "fallbacks_used": 0, "elapsed_ms": 12}


def _result(text, verdict, freshness, evidence=()):
    claim = Claim(id=text[:3], text=text, category=Category.PRICING)
    return ClaimResult(claim=claim, verdict=verdict, freshness=freshness, breakdown=BREAKDOWN,
                       explanation=f"why {text}", evidence=list(evidence))


def _report(refreshed="Copilot costs $10."):
    evidence = [
        Evidence(title="a", url="https://a.example", snippet="", published_date="2026-01",
                 stance="contradicts"),
        Evidence(title="b", url="https://b.example", snippet="", stance="contradicts"),
        Evidence(title="c", url="https://c.example", snippet="", stance="supports"),
    ]
    claims = [_result("Copilot costs $5.", Verdict.OUTDATED, 20, evidence),
              _result("Python exists.", Verdict.CURRENT, 95)]
    return CheckReport(answer="Copilot costs $5.", overall_freshness=57, grade="C", claims=claims,
                       refreshed_answer=refreshed, checked_at="2026-12-23", mode="offline",
                       stats=STATS)


@pytest.fixture
def fake_guard(monkeypatch):
    calls = {"report": _report()}

    class FakeGuard:
        async def check(self, req):
            calls["request"] = req
            return calls["report"]

        async def aclose(self):
            calls["closed"] = True

    monkeypatch.setattr(cli, "StaleGuard", FakeGuard)
    monkeypatch.setattr(pipeline, "StaleGuard", FakeGuard)
    return calls


def test_file_input_prints_verdicts_and_evidence(tmp_path, fake_guard, capsys):
    answer = tmp_path / "answer.txt"
    answer.write_text("Copilot costs $5.")
    assert cli.main([str(answer), "-q", "price?", "-k", "2024-01"]) == 0
    req = fake_guard["request"]
    assert (req.answer, req.question, req.knowledge_date) == ("Copilot costs $5.", "price?", "2024-01")
    assert fake_guard["closed"]
    out = capsys.readouterr().out
    assert "StaleGuard [offline]  overall freshness 57/100 - C" in out
    assert " ❌  20  [pricing] Copilot costs $5." in out
    assert "-> why Copilot costs $5." in out
    assert "https://a.example (2026-01)" in out
    assert "https://b.example (undated)" in out
    assert "https://c.example" not in out
    assert " ✅  95  [pricing] Python exists." in out
    assert "why Python exists." not in out
    assert "Refreshed answer:\nCopilot costs $10." in out
    assert "2 claims · 3 searches · 4 LLM calls via Bifrost · 0 fallbacks · 12 ms" in out


def test_stdin_input_without_refresh(monkeypatch, fake_guard, capsys):
    fake_guard["report"] = _report(refreshed="Copilot costs $5.")
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert cli.main([]) == 0
    assert fake_guard["request"].answer == "from stdin"
    assert "Refreshed answer" not in capsys.readouterr().out


def test_json_output(monkeypatch, fake_guard, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("x"))
    assert cli.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["overall_freshness"] == 57 and data["claims"][0]["verdict"] == "outdated"


@pytest.mark.parametrize("threshold,code", [(57, 0), (58, 1)])
def test_fail_under(monkeypatch, fake_guard, threshold, code):
    monkeypatch.setattr("sys.stdin", io.StringIO("x"))
    assert cli.main(["--json", "--fail-under", str(threshold)]) == code


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_module_entry_point_exits_with_main_code(monkeypatch, fake_guard):
    monkeypatch.setattr(sys, "argv", ["staleguard", "--json", "--fail-under", "90"])
    monkeypatch.setattr("sys.stdin", io.StringIO("x"))
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("staleguard.cli", run_name="__main__")
    assert exc.value.code == 1
