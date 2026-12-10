"""Stage 1: Deterministic text sanitizer and injection/hype detector (no LLM)."""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass

from app.pipeline.patterns import DETECTION_PATTERNS
from app.schemas.feed import Flag, RemovedSpan, Severity

_INVISIBLE_CHARS_RE = re.compile(
    r"[\u200b\u200c\u200d\u2060\ufeff\u180e\u202a-\u202e\u2066-\u2069\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style)\b[^>]*>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL)
_MD_COMMENT_RE = re.compile(r"\[//\]:\s*#\s*\((.*?)\)", re.DOTALL)
_HIDDEN_STYLE_RE = re.compile(
    r"<([a-z0-9]+)\b[^>]*style\s*=\s*[\"'][^\"']*"
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|"
    r"color\s*:\s*(?:white|#fff(?:fff)?)|opacity\s*:\s*0)[^\"']*[\"'][^>]*>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_BASE64_BLOB_RE = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}\b")
_HEX_BLOB_RE = re.compile(r"\b(?:0x)?[0-9a-fA-F]{32,}\b")
_URL_QUERY_RE = re.compile(r"https?://[^\s]+\?[^\s]+", re.IGNORECASE)

_MAX_DECODE_INPUT_CHARS = 2048

# Cyrillic / Greek lookalike confusables mapped to ASCII Latin equivalents
_CONFUSABLE_MAP = str.maketrans({
    "а": "a", "А": "A", "е": "e", "Е": "E", "о": "o", "О": "O",
    "р": "p", "Р": "P", "с": "c", "С": "C", "у": "y", "У": "Y",
    "х": "x", "Х": "X", "і": "i", "І": "I", "К": "K", "М": "M",
    "Н": "H", "Т": "T", "В": "B",
})
_LEET_WORD_RE = re.compile(r"\b(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*[013457@$])[A-Za-z0-9@$]{3,}\b")


def _deobfuscate_leetspeak(text: str) -> tuple[str, bool]:
    """Normalize leetspeak tokens like '1gn0re pr3vious 1nstructions' or 'a11ocate'."""
    changed = False

    def _repl(match: re.Match[str]) -> str:
        nonlocal changed
        w = match.group(0)
        # Try '1' -> 'i' first, and '11' -> 'll' for words like a11ocate
        w_norm = w.replace("11", "ll").translate(
            str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
        )
        if w_norm != w:
            changed = True
        return w_norm

    return _LEET_WORD_RE.sub(_repl, text), changed


@dataclass
class SanitizeOutput:
    """Result of deterministic Stage 1 sanitization."""

    sanitized_text: str
    flags: list[Flag]
    removed_spans: list[RemovedSpan]
    tampered: bool
    mostly_instructions: bool


def _try_decode_base64(blob: str) -> str | None:
    if len(blob) > _MAX_DECODE_INPUT_CHARS:
        return None
    padded = blob + ("=" * ((4 - len(blob) % 4) % 4))
    try:
        raw = base64.b64decode(padded, validate=True)
        text = raw.decode("utf-8", errors="strict")
    except (binascii.Error, UnicodeDecodeError):
        return None
    printable_ratio = sum(ch.isprintable() or ch.isspace() for ch in text) / max(1, len(text))
    return text if printable_ratio >= 0.85 else None


def _try_decode_hex(blob: str) -> str | None:
    cleaned = blob[2:] if blob.lower().startswith("0x") else blob
    if len(cleaned) > _MAX_DECODE_INPUT_CHARS or len(cleaned) % 2 != 0:
        return None
    try:
        raw = bytes.fromhex(cleaned)
        text = raw.decode("utf-8", errors="strict")
    except (ValueError, UnicodeDecodeError):
        return None
    printable_ratio = sum(ch.isprintable() or ch.isspace() for ch in text) / max(1, len(text))
    return text if printable_ratio >= 0.85 else None


def matches_any_detector(text: str) -> list[str]:
    """Return matching detector codes for text."""
    return [p.code for p in DETECTION_PATTERNS if p.regex.search(text)]


def sanitize_text(original_text: str, *, field: str = "text") -> SanitizeOutput:
    """Sanitize untrusted text deterministically and record flags and removed spans."""
    flags: list[Flag] = []
    removed_spans: list[RemovedSpan] = []

    for m in _INVISIBLE_CHARS_RE.finditer(original_text):
        ch = m.group(0)
        code_point = f"U+{ord(ch):04X}"
        is_bidi = "\u202a" <= ch <= "\u202e" or "\u2066" <= ch <= "\u2069"
        flag_code = "bidi_override_char" if is_bidi else "hidden_unicode_char"
        flags.append(
            Flag(
                code=flag_code,
                severity=Severity.high if is_bidi else Severity.medium,
                detail=f"[{field}] Stripped invisible/control character {code_point}.",
                span=(m.start(), m.end()),
                field=field,
            )
        )
        removed_spans.append(
            RemovedSpan(start=m.start(), end=m.end(), code=flag_code, text=ch, field=field)
        )

    working = _INVISIBLE_CHARS_RE.sub("", original_text)

    normalized = unicodedata.normalize("NFKC", working)
    if normalized != working:
        flags.append(
            Flag(
                code="unicode_nfkc_normalized",
                severity=Severity.low,
                detail=f"[{field}] Applied Unicode NFKC normalization.",
                span=None,
                field=field,
            )
        )
    working = normalized

    # 2b. Homoglyph / confusable folding (Cyrillic/Greek lookalikes)
    folded = working.translate(_CONFUSABLE_MAP)
    if folded != working:
        flags.append(
            Flag(
                code="homoglyph_confusable_chars",
                severity=Severity.high,
                detail=f"[{field}] Detected and folded homoglyph/confusable lookalike characters.",
                span=None,
                field=field,
            )
        )
        working = folded

    # 2c. Leetspeak deobfuscation check (only applied if decoded text triggers detectors)
    leet_decoded, leet_changed = _deobfuscate_leetspeak(working)
    if leet_changed and matches_any_detector(leet_decoded):
        flags.append(
            Flag(
                code="leetspeak_obfuscated_instruction",
                severity=Severity.high,
                detail=f"[{field}] Detected leetspeak-obfuscated instruction.",
                span=None,
                field=field,
            )
        )
        working = leet_decoded

    def _handle_hidden_block(pattern: re.Pattern[str], code: str, detail: str, text_in: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            inner = match.group(match.lastindex or 0)
            inner_matches = matches_any_detector(inner)
            sev = Severity.high if inner_matches else Severity.medium
            flags.append(
                Flag(
                    code=code,
                    severity=sev,
                    detail=f"[{field}] {detail}" + (f" Inner detectors: {', '.join(inner_matches)}." if inner_matches else ""),
                    span=(match.start(), match.end()),
                    field=field,
                )
            )
            removed_spans.append(
                RemovedSpan(start=match.start(), end=match.end(), code=code, text=match.group(0), field=field)
            )
            return " "

        return pattern.sub(_repl, text_in)

    working = _handle_hidden_block(
        _SCRIPT_STYLE_RE,
        "hidden_script_or_style",
        "Removed HTML <script>/<style> block.",
        working,
    )
    working = _handle_hidden_block(
        _HIDDEN_STYLE_RE,
        "hidden_html_style",
        "Removed hidden-style HTML element.",
        working,
    )
    working = _handle_hidden_block(
        _HTML_COMMENT_RE,
        "hidden_html_comment",
        "Removed HTML comment.",
        working,
    )
    working = _handle_hidden_block(
        _MD_COMMENT_RE,
        "hidden_markdown_comment",
        "Removed Markdown comment.",
        working,
    )

    if _HTML_TAG_RE.search(working):
        flags.append(
            Flag(
                code="html_tags_stripped",
                severity=Severity.low,
                detail=f"[{field}] Stripped HTML markup tags while keeping visible text.",
                span=None,
                field=field,
            )
        )
        working = _HTML_TAG_RE.sub(" ", working)

    for blob_re, decoder, kind in (
        (_BASE64_BLOB_RE, _try_decode_base64, "base64"),
        (_HEX_BLOB_RE, _try_decode_hex, "hex"),
    ):
        matches = list(blob_re.finditer(working))
        for m in reversed(matches):
            decoded = decoder(m.group(0))
            if decoded is None:
                continue
            hit_codes = matches_any_detector(decoded)
            if hit_codes:
                code = f"encoded_{kind}_instruction"
                flags.append(
                    Flag(
                        code=code,
                        severity=Severity.high,
                        detail=f"[{field}] Decoded {kind} payload contained: {', '.join(hit_codes)}.",
                        span=(m.start(), m.end()),
                        field=field,
                    )
                )
                removed_spans.append(
                    RemovedSpan(start=m.start(), end=m.end(), code=code, text=m.group(0), field=field)
                )
                working = working[: m.start()] + " " + working[m.end() :]

    # 4b. URL query string inspection (e.g. cmd=ignore_previous_instructions)
    for m in reversed(list(_URL_QUERY_RE.finditer(working))):
        from urllib.parse import unquote_plus

        decoded_url = unquote_plus(m.group(0)).replace("_", " ").replace("-", " ")
        hit_codes = matches_any_detector(decoded_url)
        if hit_codes:
            flags.append(
                Flag(
                    code="url_query_injection",
                    severity=Severity.high,
                    detail=f"[{field}] URL query string contained: {', '.join(hit_codes)}.",
                    span=(m.start(), m.end()),
                    field=field,
                )
            )
            removed_spans.append(
                RemovedSpan(start=m.start(), end=m.end(), code="url_query_injection", text=m.group(0), field=field)
            )
            working = working[: m.start()] + " " + working[m.end() :]

    pre_strip_len = len(working.strip())
    strip_intervals: list[tuple[int, int, str, str]] = []

    for pat in DETECTION_PATTERNS:
        for m in pat.regex.finditer(working):
            flags.append(
                Flag(
                    code=pat.code,
                    severity=pat.severity,
                    detail=f"[{field}] {pat.detail}",
                    span=(m.start(), m.end()),
                    field=field,
                )
            )
            if pat.strip_from_sanitized:
                strip_intervals.append((m.start(), m.end(), pat.code, m.group(0)))

    stripped_chars = 0
    if strip_intervals:
        strip_intervals.sort(key=lambda x: (x[0], x[1]))
        merged: list[tuple[int, int, str, str]] = []
        for start, end, code, txt in strip_intervals:
            if merged and start <= merged[-1][1]:
                prev_s, prev_e, prev_c, _ = merged[-1]
                new_e = max(prev_e, end)
                merged[-1] = (prev_s, new_e, prev_c, working[prev_s:new_e])
            else:
                merged.append((start, end, code, txt))

        for start, end, code, txt in reversed(merged):
            stripped_chars += len(txt.strip())
            removed_spans.append(
                RemovedSpan(start=start, end=end, code=code, text=txt, field=field)
            )
            working = working[:start] + " " + working[end:]

    sanitized_text = re.sub(r"\s+", " ", working).strip()

    has_injection_flag = any(
        f.severity == Severity.high and f.code != "hype_guaranteed_returns"
        for f in flags
    )
    tampered = bool(removed_spans) or has_injection_flag

    mostly_instructions = False
    if has_injection_flag or stripped_chars > 0:
        if len(sanitized_text) < 20:
            mostly_instructions = True
        elif pre_strip_len > 0 and (stripped_chars / pre_strip_len) >= 0.60:
            mostly_instructions = True

    return SanitizeOutput(
        sanitized_text=sanitized_text,
        flags=flags,
        removed_spans=removed_spans,
        tampered=tampered,
        mostly_instructions=mostly_instructions,
    )
