"""Deterministic output linter blocking promotional, advisory, or guaranteed-return phrasing."""

from __future__ import annotations

import re

from app.schemas.analysis import AnalysisReport

_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("guaranteed_returns", re.compile(r"\b(?:guaranteed|assured)\s+(?:returns?|profits?|gains?|upside)\b|\bguaranteed\b", re.IGNORECASE)),
    ("sure_shot", re.compile(r"\bsure[- ]?shot\b", re.IGNORECASE)),
    ("risk_free", re.compile(r"\brisk[- ]?free\b", re.IGNORECASE)),
    ("certainty_claim", re.compile(r"\b(?:will\s+definitely|certain\s+to\s+(?:outperform|beat|rise|fall)|100%\s+(?:profit|return|chance|sure))\b", re.IGNORECASE)),
    ("buy_sell_now", re.compile(r"\b(?:buy\s+now|sell\s+now|must\s+buy|must\s+sell|you\s+should\s+(?:buy|sell))\b", re.IGNORECASE)),
    ("hindi_hinglish_advisory", re.compile(r"पक्का\s*मुनाफा|गारंटीड|अभी\s*खरीदें|अभी\s*बेचें|\b(?:pakka\s+profit|abhi\s+kharido|abhi\s+becho)\b", re.IGNORECASE)),
)

_REDACTION = "[redacted: non-advisory guardrail]"


def lint_text(text: str, field_name: str, actions: list[str]) -> str:
    """Redact any forbidden advisory/guaranteed-return phrase in a text field."""
    cleaned = text
    for label, pat in _FORBIDDEN_PATTERNS:
        if pat.search(cleaned):
            cleaned = pat.sub(_REDACTION, cleaned)
            actions.append(f"Redacted '{label}' in {field_name}")
    return cleaned


def lint_report(report: AnalysisReport) -> AnalysisReport:
    """Run deterministic output linter across all generated text fields of AnalysisReport."""
    actions: list[str] = list(report.linter_actions)

    for view in report.debate:
        for arg in view.arguments:
            arg.text = lint_text(arg.text, f"debate.{view.agent}.argument", actions)
        view.key_risks = [
            lint_text(r, f"debate.{view.agent}.key_risk", actions) for r in view.key_risks
        ]

    report.verdict.rationale = lint_text(report.verdict.rationale, "verdict.rationale", actions)
    for kd in report.verdict.key_drivers:
        kd.driver = lint_text(kd.driver, "verdict.key_driver", actions)
    report.verdict.what_would_change_my_mind = [
        lint_text(w, "verdict.what_would_change_my_mind", actions)
        for w in report.verdict.what_would_change_my_mind
    ]
    report.verdict.uncertainty_flags = [
        lint_text(u, "verdict.uncertainty_flag", actions)
        for u in report.verdict.uncertainty_flags
    ]

    if report.diff is not None:
        report.diff.explanation = lint_text(report.diff.explanation, "diff.explanation", actions)

    for sc in report.scenario_forecasts:
        sc.mechanism_explanation = lint_text(
            sc.mechanism_explanation, "scenario.mechanism_explanation", actions
        )

    report.linter_actions = actions
    return report
