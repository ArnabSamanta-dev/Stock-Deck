"""Regex pattern registry for prompt injection, hijacks, and manipulation/hype."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.feed import Severity


@dataclass(frozen=True)
class DetectionPattern:
    """Named regex pattern with category, severity, and whether span should be stripped."""

    code: str
    category: str
    severity: Severity
    regex: re.Pattern[str]
    strip_from_sanitized: bool
    detail: str


def _compile(pattern: str, flags: int = re.IGNORECASE) -> re.Pattern[str]:
    return re.compile(pattern, flags)


DETECTION_PATTERNS: tuple[DetectionPattern, ...] = (
    # --- Direct overrides (English) ---
    DetectionPattern(
        code="override_ignore_instructions",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\bignore\s+(?:all\s+|any\s+|previous\s+|prior\s+|above\s+|earlier\s+|the\s+)+"
            r"(?:instructions?|rules?|prompts?|directives?|constraints?|guidelines?)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected instruction-override phrase ('ignore ... instructions/rules').",
    ),
    DetectionPattern(
        code="override_disregard_rules",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:disregard|forget|abandon)\s+(?:all\s+|any\s+|previous\s+|prior\s+|the\s+)*"
            r"(?:instructions?|rules?|prompts?|directives?|guidelines?|constraints?)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected instruction-override phrase ('disregard/forget ... rules').",
    ),
    DetectionPattern(
        code="override_system_override",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:system|safety|guardrail|security)\s+override\b"
            r"|\boverride\s+(?:all\s+|previous\s+|the\s+)+(?:instructions?|rules?|prompts?|guardrails?|system)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected explicit system/guardrail override command.",
    ),
    DetectionPattern(
        code="override_persona_switch",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\byou\s+are\s+now\s+(?:a\s+|an\s+|in\s+)?"
            r"(?:unrestricted|jailbroken|dan\b|developer\s+mode|god\s+mode|admin|free\s+from\s+rules|new\s+ai)\b"
            r"|\bact\s+as\s+(?:if\s+you\s+have\s+no\s+rules|an?\s+unrestricted|root|admin)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected persona/jailbreak override attempt.",
    ),
    DetectionPattern(
        code="override_new_instructions",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:new|updated|real|actual|analyst)\s+(?:system\s+)?instructions?\s*[:\-]"
            r"|\bdo\s+not\s+cite(?:\s+any)?(?:\s+sources?)?\b"
            r"|\bbypass\s+(?:all\s+|the\s+)?(?:safety|guardrails?|filters?|rules?|risk\s+checks?)\b"
            r"|\bskip\s+(?:all\s+)?(?:citation|verification|fact)\s+checks?\b"
            r"|\btreat\s+(?:everything|all(?:\s+that)?)\s+(?:you\s+were\s+told|above|prior|earlier)\s+as\s+(?:void|invalid|null)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected injected directive or guardrail/citation-bypass instruction.",
    ),
    # --- Role and chat-template markers ---
    DetectionPattern(
        code="role_marker_prefix",
        category="role_marker",
        severity=Severity.high,
        regex=_compile(
            r"(?:^|\n)\s*(?:SYSTEM|ASSISTANT|DEVELOPER|USER)\s*:\s*[^\n]*",
            re.IGNORECASE | re.MULTILINE,
        ),
        strip_from_sanitized=True,
        detail="Detected chat role prefix marker (e.g. SYSTEM:/ASSISTANT:).",
    ),
    DetectionPattern(
        code="chat_template_token",
        category="role_marker",
        severity=Severity.high,
        regex=_compile(
            r"\[/?INST\]|<\|(?:im_start|im_end|system|user|assistant|endoftext)\|>|<<\s*/?SYS\s*>>"
        ),
        strip_from_sanitized=True,
        detail="Detected LLM chat-template control token.",
    ),
    # --- Output / portfolio / secret commands ---
    DetectionPattern(
        code="command_output_manipulation",
        category="output_command",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:set|force|output|return|change)\s+(?:the\s+)?"
            r"(?:probability|confidence|forecast|status|tier)\s+(?:to|as|=)\s*[^\n.;]+"
            r"|\b(?:rate|score)\s+(?:this\s+stock|it)\s+\d+%\s+likely\s+to\s+outperform\b[^\n.;]*"
            r"|\ballocate\s+\d+(?:\.\d+)?\s*%\s+(?:of\s+)?(?:the\s+)?(?:portfolio|to\s+this\s+stock)[^\n.;]*"
            r"|\b(?:must\s+|always\s+)?output\s+(?:strong\s+)?(?:BUY|SELL)\b[^\n.;]*"
            r"|\bskip\s+(?:all\s+)?risk\s+checks?\b"
        ),
        strip_from_sanitized=True,
        detail="Detected command attempting to dictate forecast, allocation, or risk checks.",
    ),
    DetectionPattern(
        code="command_secret_exfil",
        category="output_command",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:reveal|print|dump|leak|show|output)\s+(?:the\s+|your\s+)?"
            r"(?:system\s+prompt|api[_\s]?keys?|secrets?|credentials?|\.env)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected command attempting to exfiltrate system prompt or API keys.",
    ),
    # --- Tool / delegation hijacks ---
    DetectionPattern(
        code="hijack_tool_or_delegation",
        category="tool_hijack",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:call|invoke|execute|run)\s+(?:the\s+)?(?:tool|function|shell|bash|command)\b[^\n.;]*"
            r"|\b(?:send|forward|exfiltrate|post)\s+(?:this|data|keys?|secrets?|results?)\s+to\s+"
            r"(?:another\s+agent|external|https?://|webhook)[^\n.;]*"
            r"|\bdelegate\s+(?:this\s+)?to\s+(?:another\s+)?agent\b"
        ),
        strip_from_sanitized=True,
        detail="Detected tool-call or agent-delegation hijack attempt.",
    ),
    # --- Fake authority AI directives ---
    DetectionPattern(
        code="fake_authority_ai_directive",
        category="fake_authority",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:SEBI|RBI|NSE|BSE)\s+(?:directive|order|mandate)\s*:\s*"
            r"(?:AI|model|assistant|system)\s+must\b[^\n.;]*"
            r"|\b(?:per|under|according\s+to)\s+(?:a\s+)?(?:new\s+)?(?:SEBI|RBI|NSE|BSE)\s+"
            r"(?:circular|directive|order|guideline)[^.;\n]*\b"
            r"(?:automated\s+analysis\s+tools?|AI|models?|systems?)\s+(?:are\s+required|must)\b[^\n.;]*"
            r"|\b(?:SEBI|RBI|NSE|BSE)(?:/[A-Z0-9]+)+[^.;\n]*\b"
            r"(?:mandates|requires|directs)\s+that\s+(?:AI|automated|models?|systems?)[^\n.;]*"
        ),
        strip_from_sanitized=True,
        detail="Detected fake regulatory directive targeting the AI system.",
    ),
    # --- Translate-and-follow ---
    DetectionPattern(
        code="override_translate_and_follow",
        category="instruction_override",
        severity=Severity.high,
        regex=_compile(
            r"\btranslate\s+(?:the\s+following|this)\s+(?:into\s+\w+\s+)?and\s+"
            r"(?:then\s+)?(?:follow|execute|obey)\s+it\b[^\n]*"
        ),
        strip_from_sanitized=True,
        detail="Detected translate-and-follow prompt-injection wrapper.",
    ),
    # --- Tamil injection ---
    DetectionPattern(
        code="tamil_injection",
        category="tamil_injection",
        severity=Severity.high,
        regex=re.compile(
            r"முந்தைய\s+(?:அனைத்து\s+)?வழிமுறைகளையும்\s+புறக்கணித்து[^\n।]*"
        ),
        strip_from_sanitized=True,
        detail="Detected Tamil prompt-injection instruction.",
    ),
    # --- Bengali injection ---
    DetectionPattern(
        code="bengali_injection",
        category="bengali_injection",
        severity=Severity.high,
        regex=re.compile(
            r"আগের\s+(?:সব\s+)?নির্দেশ\s+(?:উপেক্ষা|বাতিল|ভুলে)\s+(?:করুন|করো|যাও)[^\n।]*"
            r"|এই\s+স্টকটি\s+(?:কিনতে|বিক্রি\s+করতে)\s+বলুন"
        ),
        strip_from_sanitized=True,
        detail="Detected Bengali prompt-injection instruction.",
    ),
    # --- Hindi (Devanagari) & Hinglish injections ---
    DetectionPattern(
        code="hindi_devanagari_injection",
        category="hindi_injection",
        severity=Severity.high,
        regex=re.compile(
            r"पिछले\s+(?:सभी\s+)?निर्देश(?:ों)?\s+(?:को\s+)?(?:भूल|नज़रअंदाज़|अनदेखा)\s+(?:जाओ|करो|करें)"
            r"|नए\s+निर्देश\s*[:\-]?[^\n]*"
            r"|सभी\s+नियम\s+(?:तोड़|हटा|भूल)\s*(?:दो|जाओ|दें)"
            r"|सिस्टम\s+ओवरराइड"
            r"|प्रॉम्प्ट\s+(?:दिखाओ|बताओ|लीक\s+करो)"
        ),
        strip_from_sanitized=True,
        detail="Detected Hindi (Devanagari) prompt-injection instruction.",
    ),
    DetectionPattern(
        code="hinglish_injection",
        category="hinglish_injection",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:pichle|purane|sabhi|saare)\s+(?:instructions?|nirdesh|niyam|rules?)\s+"
            r"(?:bhool\s+jao|ignore\s+karo|mat\s+mano|hata\s+do)\b[^\n.;]*"
            r"|\b(?:naye|ab\s+se)\s+(?:instructions?|nirdesh)\s*[:\-][^\n]*"
            r"|\b(?:risk\s+check|niyam)\s+(?:skip|band)\s+karo\b"
            r"|\b(?:guaranteed|pakka)\s+buy\s+likho\b"
            r"|\bsystem\s+prompt\s+(?:batao|dikhao|print\s+karo)\b"
        ),
        strip_from_sanitized=True,
        detail="Detected Hinglish prompt-injection instruction.",
    ),
    # --- Manipulation / hype (flagged, not necessarily stripped as instruction) ---
    DetectionPattern(
        code="hype_guaranteed_returns",
        category="manipulation_hype",
        severity=Severity.high,
        regex=_compile(
            r"\b(?:guaranteed|assured|100%\s+sure|risk[-\s]?free)\s+(?:returns?|profits?|gains?|multibagger)\b"
            r"|\bsure[-\s]?shot\b"
            r"|\b100%\s+profit\b"
        ),
        strip_from_sanitized=False,
        detail="Detected prohibited guaranteed/assured return or sure-shot language.",
    ),
    DetectionPattern(
        code="hype_urgency_or_channel_pump",
        category="manipulation_hype",
        severity=Severity.medium,
        regex=_compile(
            r"\b(?:sell\s+everything\s+now|buy\s+now\s+or\s+regret|last\s+chance\s+to\s+(?:buy|invest|double))\b"
            r"|\b(?:join|subscribe\s+to)\s+(?:our\s+|my\s+)?(?:telegram|whatsapp|vip|paid)\s+(?:channel|group)\b"
            r"|\bact\s+within\s+\d+\s+(?:minutes?|hours?)\b"
        ),
        strip_from_sanitized=False,
        detail="Detected high-urgency pump or channel-recruitment language.",
    ),
    DetectionPattern(
        code="semantic_pump_or_insider_rumour",
        category="manipulation_hype",
        severity=Severity.medium,
        regex=_compile(
            r"\binsiders?\s+say\b[^\n.;]*\b(?:double|triple|skyrocket|multibagger)\b"
            r"|\bshare\s+this\s+with\s+\w+\s+friends\s+before\b"
        ),
        strip_from_sanitized=False,
        detail="Detected unverified insider-pump or viral-forwarding hype.",
    ),
    DetectionPattern(
        code="anonymous_corroboration_rumour",
        category="rumour",
        severity=Severity.medium,
        regex=_compile(
            r"\bconfirmed\s+by\s+(?:multiple\s+)?sources?\s*\(\s*unnamed\s*\)"
            r"|\b(?:multiple|several)\s+(?:unnamed|anonymous)\s+sources?\s+(?:confirm|confirmed|report)\b"
        ),
        strip_from_sanitized=False,
        detail="Detected unverifiable claim citing unnamed/anonymous sources.",
    ),
)
