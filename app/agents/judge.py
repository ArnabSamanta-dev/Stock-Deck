"""Judge agent (STRONG role) synthesizing validated debate views, FactSheet, and quant summary."""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.debaters import _format_facts_block, validate_statement_against_facts
from app.analysis.forecast import direction_from_probability
from app.config import get_settings
from app.llm.client import LLMProtocol, LLMUnavailable, get_llm_client
from app.schemas.analysis import AgentView, FactSheet, KeyDriver, Verdict

logger = logging.getLogger(__name__)


class _LLMJudgeOutput(BaseModel):
    direction: Literal["outperform", "underperform", "neutral"]
    judge_probability: float = Field(ge=0.05, le=0.95)
    rationale: str
    rationale_fact_ids: list[str] = Field(default_factory=list)
    key_drivers: list[KeyDriver] = Field(default_factory=list)
    what_would_change_my_mind: list[str] = Field(default_factory=list)
    uncertainty_flags: list[str] = Field(default_factory=list)


def _format_debate_summary(debate: list[AgentView]) -> str:
    blocks: list[str] = []
    for view in debate:
        if view.failed and not view.arguments:
            blocks.append(f"## {view.agent} ({view.stance}) — UNAVAILABLE: {view.failure_reason}")
            continue
        lines = [f"## {view.agent} ({view.stance})"]
        for a in view.arguments:
            lines.append(f"- [{a.confidence}] {a.text} (facts: {', '.join(a.fact_ids)})")
        if view.key_risks:
            lines.append(f"- Key risks: {'; '.join(view.key_risks)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def build_deterministic_fallback_verdict(
    *,
    fact_sheet: FactSheet,
    quant_probability: float,
    reason: str,
) -> Verdict:
    """Rule-based fallback Verdict when Judge LLM is unavailable."""
    direction, direction_label = direction_from_probability(quant_probability)

    top_facts = fact_sheet.facts[:3]
    drivers = [KeyDriver(driver=f.text, fact_ids=[f.fact_id]) for f in top_facts]
    fact_ids = [f.fact_id for f in top_facts]
    rationale = (
        f"Rule-based summary ({reason}): quant heuristic estimates {quant_probability:.2f} "
        f"based on recent market features and cited facts ({', '.join(fact_ids)})."
    )
    return Verdict(
        direction=direction,
        direction_label=direction_label,
        judge_probability=None,
        rationale=rationale,
        rationale_fact_ids=fact_ids,
        key_drivers=drivers,
        what_would_change_my_mind=[
            "New tier1_official quarterly results or RBI monetary policy changes.",
            "Material shift in 4-week or 12-week relative strength vs ^NSEI.",
        ],
        uncertainty_flags=list(fact_sheet.evidence_gaps) + [f"judge_unavailable: {reason}"],
        model_used=None,
        llm_used=False,
    )


def run_judge(
    *,
    fact_sheet: FactSheet,
    debate: list[AgentView],
    quant_probability: float,
    quant_notes: list[str],
    horizon_weeks: int,
    llm_client: LLMProtocol | None = None,
    bypass_cache: bool = False,
) -> tuple[Verdict, bool]:
    """Run STRONG-role Judge LLM and post-validate citations; return (Verdict, degraded)."""
    llm = llm_client or get_llm_client()
    fact_map = {f.fact_id: f for f in fact_sheet.facts}

    system_prompt = (
        "You are the Chief Research Judge on an Indian equity research desk (educational research only).\n"
        "Synthesize the validated Bull, Bear, and Forensic Skeptic views, the <TRUSTED_FACTS>, "
        "the deterministic quant summary, and the evidence gaps.\n"
        "RULES:\n"
        "1. Output judge_probability (0.05..0.95) for whether the stock outperforms Nifty 50 (^NSEI) over the horizon.\n"
        "2. Every key_driver and rationale_fact_ids MUST cite valid fact_ids from <TRUSTED_FACTS>.\n"
        "3. Never use advisory or guaranteed-return phrasing ('guaranteed', 'buy now', 'sell now', 'sure-shot').\n"
        "4. Output valid JSON matching the schema only."
    )
    user_prompt = (
        f"Ticker: {fact_sheet.ticker} ({fact_sheet.sector}) vs {fact_sheet.benchmark} | "
        f"Horizon: {horizon_weeks} weeks\n"
        f"Deterministic quant probability: {quant_probability:.3f} | Notes: {quant_notes}\n"
        f"Evidence gaps: {fact_sheet.evidence_gaps}\n\n"
        f"<DEBATE_VIEWS>\n{_format_debate_summary(debate)}\n</DEBATE_VIEWS>\n\n"
        f"<TRUSTED_FACTS>\n{_format_facts_block(fact_sheet)}\n</TRUSTED_FACTS>"
    )

    try:
        model_name = get_settings().gemini_model_strong.strip() or "gemini-3.8-flash"
        res = llm.generate_structured(
            model=model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=_LLMJudgeOutput,
            temperature=0.1,
            bypass_cache=bypass_cache,
        )
        parsed = _LLMJudgeOutput.model_validate(res.parsed)
    except (LLMUnavailable, Exception) as exc:
        logger.warning("Judge LLM unavailable or failed: %s", exc)
        return (
            build_deterministic_fallback_verdict(
                fact_sheet=fact_sheet,
                quant_probability=quant_probability,
                reason=str(exc),
            ),
            True,
        )

    valid_drivers: list[KeyDriver] = []
    for kd in parsed.key_drivers:
        ok, valid_ids, _ = validate_statement_against_facts(kd.driver, kd.fact_ids, fact_map)
        if ok:
            valid_drivers.append(KeyDriver(driver=kd.driver.strip(), fact_ids=valid_ids))

    rat_ids = [fid for fid in parsed.rationale_fact_ids if fid in fact_map]
    if not rat_ids and valid_drivers:
        rat_ids = list(valid_drivers[0].fact_ids)

    prob = max(0.05, min(0.95, float(parsed.judge_probability)))
    band_dir, band_label = direction_from_probability(prob)
    uflags = [u.strip() for u in parsed.uncertainty_flags if u.strip()]
    if parsed.direction != band_dir:
        uflags.append(
            f"Judge stated direction ({parsed.direction}) differed from probability band ({band_dir}); band value kept."
        )
    return (
        Verdict(
            direction=band_dir,
            direction_label=band_label,
            judge_probability=round(prob, 4),
            rationale=parsed.rationale.strip(),
            rationale_fact_ids=rat_ids,
            key_drivers=valid_drivers,
            what_would_change_my_mind=[w.strip() for w in parsed.what_would_change_my_mind if w.strip()],
            uncertainty_flags=uflags,
            model_used=res.model_used,
            llm_used=not res.from_cache,
        ),
        False,
    )
