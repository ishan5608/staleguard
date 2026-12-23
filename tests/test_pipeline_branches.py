"""Offline tests for less-travelled branches of staleguard/pipeline.py."""
import pytest

from staleguard.config import Settings
from staleguard.models import Category, CheckRequest, Claim, ClaimResult, Evidence, ScoreBreakdown, Verdict
from staleguard.pipeline import StaleGuard
from tests.test_staleguard import run


class FakeLLM:
    """Stands in for BifrostClient: returns a canned JSON reply, records aclose()."""

    def __init__(self, reply):
        self.reply = reply
        self.closed = False

    async def chat_json(self, messages, **kwargs):
        return self.reply

    async def aclose(self):
        self.closed = True


def _guard(reply=None):
    return StaleGuard(Settings(mode="offline"), llm=FakeLLM(reply))


def _result(current="", value="", evidence=()):
    br = ScoreBreakdown(prior_risk=0, verdict_score=0, evidence_recency=0, source_agreement=0, confidence=1)
    claim = Claim(id="c1", text="Node.js 18 is the active LTS line.", category=Category.API_VERSION, value=value)
    return ClaimResult(claim=claim, verdict=Verdict.OUTDATED, freshness=5, breakdown=br,
                       current_value=current, evidence=list(evidence))


def test_extract_reclassifies_unknown_category_and_drops_empty_claims():
    g = _guard({"claims": [
        {"text": "ChatGPT Plus costs $20 per month.", "category": "not-a-category"},
        {"text": "", "span": "", "category": "pricing"},
    ]})
    claims = run(g.extract(CheckRequest(answer="ChatGPT Plus costs $20 per month."), []))
    assert len(claims) == 1
    assert claims[0].category == Category.PRICING and claims[0].time_sensitive


@pytest.mark.parametrize("verdict", ["bogus", "skipped"])
def test_judge_maps_invalid_and_skipped_verdicts_to_unverified(verdict):
    g = _guard({"verdict": verdict, "stances": {"x": "supports", "9": "contradicts", "1": "weird"}})
    ev = [Evidence(title="t", url="https://a.test", snippet="s")]
    claim = _result().claim
    got, current, conf, _ = run(g._judge_llm(claim, ev, []))
    assert got == Verdict.UNVERIFIED and current == "" and conf == 0.5
    assert ev[0].stance == "neutral"


def test_cite_without_evidence_adds_no_source():
    sources = []
    assert StaleGuard._cite(_result(), sources) == "" and sources == []


LONG = "Node.js 24 is the Active LTS release line as of late 2025."


@pytest.mark.parametrize("current,expected", [
    (LONG, LONG.rstrip(".") + " [1]."),                                   # stale statement replaced
    ("24", "Node.js 18 is the active LTS line (outdated: now 24 [1])."),  # no old value to swap
    ("", "Node.js 18 is the active LTS line (outdated [1])."),
])
def test_fix_span_fallbacks(current, expected):
    assert StaleGuard._fix_span("Node.js 18 is the active LTS line.", _result(current=current), " [1]") == expected


def test_deterministic_rewrite_skips_missing_spans():
    g = _guard()
    ev = [Evidence(title="t", url="https://nodejs.org", snippet="s", stance="contradicts")]
    answer = "Something unrelated."
    assert g._rewrite_deterministic(answer, [_result(current="24", value="18", evidence=ev)], []) == answer


def test_aclose_closes_clients():
    g = _guard()
    run(g.aclose())
    assert g.llm.closed
