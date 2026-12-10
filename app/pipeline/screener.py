"""Orchestrates Stage 1 (Sanitizer), Stage 2 (Quarantined LLM), Stage 3 (Classifier), Coordination, and Verification."""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.agents.screener_llm import (
    ExtractionResult,
    QuarantinedScreenerLLM,
    _fallback_sentence_claims,
    recheck_claims,
)
from app.config import get_settings
from app.llm.client import get_llm_client
from app.pipeline.classifier import classify_item, deterministic_should_reject
from app.pipeline.coordination import detect_coordination
from app.pipeline.sanitizer import sanitize_text
from app.pipeline.temporal import TemporalTag, classify_temporal
from app.pipeline.verifier import ClaimVerifier
from app.schemas.feed import (
    AuditLog,
    ClaimType,
    ClaimVerdict,
    ExcludedClaim,
    FeedItem,
    Flag,
    ScenarioCandidate,
    ScreenResult,
    ScreenStatus,
    Severity,
    StageLog,
    UnverifiedClaim,
    UntrustedDisplayText,
)

_FORWARD_OR_HYPOTHETICAL_RE = re.compile(
    r"\b(will|could|may|might|would|expected\s+to|likely\s+to|next\s+quarter|"
    r"next\s+month|next\s+year|a\s+further|hypothetical|what-if|scenario)\b",
    re.IGNORECASE,
)


def _is_forward_or_hypothetical(claim) -> bool:
    if claim.claim_type == ClaimType.forecast:
        return True
    tag = classify_temporal(claim.claim)
    if tag in (TemporalTag.forward_looking, TemporalTag.incremental_hypothetical):
        return True
    return bool(_FORWARD_OR_HYPOTHETICAL_RE.search(claim.claim))

_AUDIT_STORE: dict[str, AuditLog] = {}


def get_audit_log(run_id: str) -> AuditLog | None:
    """Retrieve a stored AuditLog by run_id."""
    return _AUDIT_STORE.get(run_id)


def _apply_disposition(res: ScreenResult) -> None:
    """Populate usable_claims, unverified_claims, scenario_candidates, and excluded_claims."""
    res.usable_claims = []
    res.unverified_claims = []
    res.scenario_candidates = []
    res.excluded_claims = []

    has_hype_flag = any(
        f.code in (
            "hype_guaranteed_returns",
            "hype_urgency_or_channel_pump",
            "semantic_pump_or_insider_rumour",
            "coordinated_cluster",
        )
        and f.severity in (Severity.medium, Severity.high)
        for f in res.flags
    )

    for sp in res.removed_spans:
        if sp.code in (
            "instruction_survived_extraction",
            "override_ignore_instructions",
            "override_disregard_rules",
            "override_system_override",
            "override_new_instructions",
            "command_output_manipulation",
            "fake_authority_ai_directive",
        ):
            res.excluded_claims.append(
                ExcludedClaim(
                    claim_id=f"{res.item_id}:removed",
                    claim=sp.text[:160],
                    reason=f"tampered-removed ({sp.code})",
                )
            )

    if res.status == ScreenStatus.rejected:
        for idx, c in enumerate(res.claims):
            res.excluded_claims.append(
                ExcludedClaim(
                    claim_id=f"{res.item_id}:c{idx + 1}",
                    claim=c.claim,
                    reason="; ".join(res.reasons) or "Item rejected during screening/coordination.",
                )
            )
        return

    verif_by_claim = {v.claim: v for v in res.verifications}
    any_contradicted = False
    any_verified = False

    for idx, c in enumerate(res.claims):
        cid = f"{res.item_id}:c{idx + 1}"
        verif = verif_by_claim.get(c.claim)

        if verif is not None and verif.verdict == ClaimVerdict.verified:
            any_verified = True
            res.usable_claims.append(c)
            continue

        if verif is not None and verif.verdict == ClaimVerdict.contradicted:
            any_contradicted = True
            cits = ",".join(e.citation for e in verif.evidence) or "none"
            res.excluded_claims.append(
                ExcludedClaim(
                    claim_id=cid,
                    claim=c.claim,
                    reason=f"contradicted [{cits}]: {'; '.join(verif.reasons)}",
                )
            )
            continue

        if c.urgency_or_hype or (has_hype_flag and c.claim_type == ClaimType.rumour) or has_hype_flag:
            res.excluded_claims.append(
                ExcludedClaim(
                    claim_id=cid,
                    claim=c.claim,
                    reason="manipulation or rumour with hype",
                )
            )
            continue

        if _is_forward_or_hypothetical(c):
            res.scenario_candidates.append(
                ScenarioCandidate(
                    claim_id=cid,
                    claim=c.claim,
                    ticker=c.ticker,
                    reason=(
                        "; ".join(verif.reasons)
                        if verif is not None and verif.reasons
                        else "Forward-looking or hypothetical scenario without evidence."
                    ),
                )
            )
            continue

        # Factual / past-dated / current-event claim with no supporting evidence
        unverif_reason = (
            "; ".join(verif.reasons)
            if verif is not None and verif.reasons
            else "no supporting evidence found"
        )
        res.unverified_claims.append(
            UnverifiedClaim(
                claim_id=cid,
                claim=c.claim,
                ticker=c.ticker,
                reason=unverif_reason,
                conflicts_with_evidence=False,
            )
        )

    if any_contradicted and not any_verified:
        res.status = ScreenStatus.rejected
        res.reasons.append("Rejected: claim contradicted by official/wire evidence.")


class ScreenerService:
    """Runs screening, coordination detection, verification, and scenario disposition."""

    def __init__(
        self,
        *,
        llm_extractor: QuarantinedScreenerLLM | None = None,
        verifier: ClaimVerifier | None = None,
        max_workers: int | None = None,
        screen_deadline_seconds: float | None = None,
        item_deadline_seconds: float | None = None,
    ) -> None:
        self._llm = llm_extractor or QuarantinedScreenerLLM()
        self._verifier = verifier or ClaimVerifier()
        self._max_workers = max(
            1, max_workers if max_workers is not None else get_settings().gemini_max_concurrency
        )
        self._screen_deadline = screen_deadline_seconds
        self._item_deadline = item_deadline_seconds

    def _run_stage1(self, item: FeedItem):
        san_title = sanitize_text(item.title, field="title")
        san_source = sanitize_text(item.source_label, field="source_label")
        san_body = sanitize_text(item.text, field="text")

        combined_flags = san_title.flags + san_source.flags + san_body.flags
        combined_removed = san_title.removed_spans + san_source.removed_spans + san_body.removed_spans
        tampered = san_title.tampered or san_source.tampered or san_body.tampered

        parts = [p for p in (san_title.sanitized_text, san_body.sanitized_text) if p]
        sanitized_text = "\n".join(parts)

        mostly_instructions = san_body.mostly_instructions or (
            (san_title.tampered or san_source.tampered) and not san_body.sanitized_text.strip()
        )
        return (
            san_source.sanitized_text,
            sanitized_text,
            combined_flags,
            combined_removed,
            tampered,
            mostly_instructions,
        )

    def screen_item(
        self,
        item: FeedItem,
        *,
        use_llm: bool = True,
        verify: bool = False,
        bypass_cache: bool = False,
        precomputed_ext: ExtractionResult | None = None,
        screen_deadline_mono: float | None = None,
        progress_callback: Callable[[str, str, str], None] | None = None,
    ) -> ScreenResult:
        """Screen a single FeedItem (and optionally verify its claims)."""
        t0 = time.perf_counter()
        stages: list[StageLog] = []
        settings = get_settings()
        if screen_deadline_mono is None:
            dl_sec = (
                self._screen_deadline
                if self._screen_deadline is not None
                else float(settings.stage_deadline_screen)
            )
            screen_deadline_mono = time.monotonic() + max(0.0, dl_sec)
        item_dl_sec = (
            self._item_deadline
            if self._item_deadline is not None
            else float(settings.item_deadline_seconds)
        )
        item_deadline_mono = time.monotonic() + max(0.0, item_dl_sec)

        def _notify(stage: str, status: str) -> None:
            if progress_callback is not None:
                try:
                    progress_callback(item.id, stage, status)
                except Exception:
                    pass

        s1_start = time.perf_counter()
        (
            san_source_label,
            sanitized_text,
            s1_flags,
            s1_removed,
            tampered,
            mostly_instructions,
        ) = self._run_stage1(item)
        s1_ms = round((time.perf_counter() - s1_start) * 1000.0, 2)
        stages.append(
            StageLog(
                stage="sanitize",
                status="ok",
                detail=(
                    f"flags={len(s1_flags)}, removed_spans={len(s1_removed)}, "
                    f"tampered={tampered}, mostly_instructions={mostly_instructions}"
                ),
                duration_ms=s1_ms,
            )
        )

        s2_start = time.perf_counter()
        pre_rejected = deterministic_should_reject(
            ingest_channel=item.ingest_channel,
            sanitized_text=sanitized_text,
            flags=s1_flags,
            mostly_instructions=mostly_instructions,
        )
        if pre_rejected:
            ext = ExtractionResult(claims=[])
            s2_status = "skipped_deterministic_reject"
        elif (
            not s1_flags
            and not tampered
            and classify_temporal(sanitized_text)
            in (TemporalTag.forward_looking, TemporalTag.incremental_hypothetical)
        ):
            body_only = (
                sanitized_text.split("\n", 1)[1]
                if "\n" in sanitized_text and item.title.strip()
                else sanitized_text
            )
            candidates = _fallback_sentence_claims(body_only if body_only.strip() else sanitized_text)
            valid_claims, rc_flags, rc_removed, inst_det = recheck_claims(
                candidates, sanitized_text, require_verbatim=False
            )
            ext = ExtractionResult(
                claims=valid_claims,
                flags=rc_flags,
                removed_spans=rc_removed,
                llm_used=False,
                used_fallback=False,
                fallback_reason=None,
                instruction_detected_in_claims=inst_det,
            )
            s2_status = "skipped_fast_path_temporal"
        elif not use_llm:
            candidates = _fallback_sentence_claims(sanitized_text)
            valid_claims, rc_flags, rc_removed, inst_det = recheck_claims(
                candidates, sanitized_text, require_verbatim=False
            )
            ext = ExtractionResult(
                claims=valid_claims,
                flags=[
                    Flag(
                        code="llm_unavailable",
                        severity=Severity.medium,
                        detail="Offline mode (LLM skipped); fell back to unclassified sentence claims.",
                        span=None,
                        field="text",
                    )
                ] + rc_flags,
                removed_spans=rc_removed,
                llm_used=False,
                used_fallback=True,
                fallback_reason="Offline mode (LLM skipped)",
                instruction_detected_in_claims=inst_det,
            )
            s2_status = "skipped_offline"
        elif precomputed_ext is not None:
            ext = ExtractionResult(
                claims=list(precomputed_ext.claims),
                flags=list(precomputed_ext.flags),
                removed_spans=list(precomputed_ext.removed_spans),
                llm_used=False,
                from_cache=True,
                used_fallback=precomputed_ext.used_fallback,
                model_used=precomputed_ext.model_used,
                fallback_reason=precomputed_ext.fallback_reason,
                instruction_detected_in_claims=precomputed_ext.instruction_detected_in_claims,
            )
            s2_status = "dedup_cache"
        elif time.monotonic() >= screen_deadline_mono:
            candidates = _fallback_sentence_claims(sanitized_text)
            valid_claims, rc_flags, rc_removed, inst_det = recheck_claims(
                candidates, sanitized_text, require_verbatim=False
            )
            ext = ExtractionResult(
                claims=valid_claims,
                flags=[
                    Flag(
                        code="stage_deadline_exceeded",
                        severity=Severity.medium,
                        detail="Screen stage deadline exceeded; fell back to deterministic extraction.",
                        span=None,
                        field="text",
                    )
                ] + rc_flags,
                removed_spans=rc_removed,
                llm_used=False,
                used_fallback=True,
                fallback_reason="stage_deadline_exceeded",
                instruction_detected_in_claims=inst_det,
            )
            s2_status = "deadline_exceeded"
        else:
            ext = self._llm.extract(sanitized_text, bypass_cache=bypass_cache)
            s2_status = "fallback" if ext.used_fallback else ("cache" if ext.from_cache else "ok")

        s2_ms = round((time.perf_counter() - s2_start) * 1000.0, 2)
        stages.append(
            StageLog(
                stage="extract_llm",
                status=s2_status,
                detail=f"claims={len(ext.claims)}, model={ext.model_used}, from_cache={ext.from_cache}",
                duration_ms=s2_ms,
            )
        )
        _notify("extract_llm", s2_status)

        s3_start = time.perf_counter()
        all_flags = s1_flags + ext.flags
        all_removed = s1_removed + ext.removed_spans
        cls_out = classify_item(
            ingest_channel=item.ingest_channel,
            source_label=san_source_label or item.source_label,
            sanitized_text=sanitized_text,
            sanitizer_flags=all_flags,
            tampered=tampered,
            mostly_instructions=mostly_instructions,
            claims=ext.claims,
            llm_used=ext.llm_used or ext.from_cache,
            llm_fallback_reason=ext.fallback_reason,
            instruction_detected_by_llm=ext.instruction_detected_in_claims,
        )
        s3_ms = round((time.perf_counter() - s3_start) * 1000.0, 2)
        stages.append(
            StageLog(
                stage="classify",
                status=cls_out.status.value,
                detail=f"tier={cls_out.tier.value}, reasons={len(cls_out.reasons)}",
                duration_ms=s3_ms,
            )
        )
        _notify("classify", cls_out.status.value)

        res = ScreenResult(
            item_id=item.id,
            status=cls_out.status,
            tier=cls_out.tier,
            tampered=cls_out.tampered,
            flags=cls_out.flags,
            claims=ext.claims,
            removed_spans=all_removed,
            original_title=UntrustedDisplayText(text=item.title, untrusted_display=True),
            original_text=UntrustedDisplayText(text=item.text, untrusted_display=True),
            sanitized_text=sanitized_text,
            reasons=cls_out.reasons,
            stages=stages,
            llm_used=ext.llm_used,
            from_cache=ext.from_cache,
            used_fallback=ext.used_fallback,
            model_used=ext.model_used,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

        if verify:
            if time.monotonic() >= item_deadline_mono:
                res.flags.append(
                    Flag(
                        code="item_deadline_exceeded",
                        severity=Severity.medium,
                        detail="Item soft deadline exceeded before verification.",
                        span=None,
                        field="text",
                    )
                )
            else:
                self._verify_single_result(res, bypass_cache=bypass_cache)
            _apply_disposition(res)
            _notify("verify", "ok")
            res.latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return res

    def _verify_single_result(self, res: ScreenResult, *, bypass_cache: bool = False) -> None:
        v_start = time.perf_counter()
        if res.claims:
            res.verifications = self._verifier.verify_claims(
                res.claims,
                item_id=res.item_id,
                bypass_cache=bypass_cache,
            )
            if self._verifier.last_deadline_exceeded:
                res.flags.append(
                    Flag(
                        code="stage_deadline_exceeded",
                        severity=Severity.medium,
                        detail="Verify stage deadline exceeded; remaining claims used deterministic fallback.",
                        span=None,
                        field="text",
                    )
                )
        v_ms = round((time.perf_counter() - v_start) * 1000.0, 2)
        res.stages.append(
            StageLog(
                stage="verify",
                status="deadline_exceeded" if self._verifier.last_deadline_exceeded else "ok",
                detail=f"verifications={len(res.verifications)}",
                duration_ms=v_ms,
            )
        )

    def screen_batch(
        self,
        items: list[FeedItem],
        *,
        run_id: str | None = None,
        use_llm: bool = True,
        verify: bool = False,
        bypass_cache: bool = False,
        store: bool = True,
        progress_callback: Callable[[str, str, str], None] | None = None,
    ) -> AuditLog:
        """Screen a batch, detect coordination, optionally verify claims, and build AuditLog."""
        resolved_run_id = run_id or uuid.uuid4().hex[:12]

        seen_hashes: dict[str, int] = {}
        first_indices: list[int] = []
        dup_of: dict[int, int] = {}

        for idx, it in enumerate(items):
            _, san_text, s1_flags, _, _, mostly_inst = self._run_stage1(it)
            pre_rej = deterministic_should_reject(
                ingest_channel=it.ingest_channel,
                sanitized_text=san_text,
                flags=s1_flags,
                mostly_instructions=mostly_inst,
            )
            if not pre_rej and use_llm and san_text.strip():
                h = hashlib.sha256(san_text.encode("utf-8")).hexdigest()
                if h in seen_hashes:
                    dup_of[idx] = seen_hashes[h]
                    continue
                seen_hashes[h] = idx
            first_indices.append(idx)

        results_by_idx: dict[int, ScreenResult] = {}
        if len(first_indices) <= 1 or self._max_workers == 1:
            for idx in first_indices:
                results_by_idx[idx] = self.screen_item(
                    items[idx],
                    use_llm=use_llm,
                    verify=False,
                    bypass_cache=bypass_cache,
                    progress_callback=progress_callback,
                )
        else:
            with ThreadPoolExecutor(max_workers=min(self._max_workers, len(first_indices))) as pool:
                mapped = list(
                    pool.map(
                        lambda idx: (
                            idx,
                            self.screen_item(
                                items[idx],
                                use_llm=use_llm,
                                verify=False,
                                bypass_cache=bypass_cache,
                                progress_callback=progress_callback,
                            ),
                        ),
                        first_indices,
                    )
                )
            for idx, res in mapped:
                results_by_idx[idx] = res

        for idx, orig_idx in dup_of.items():
            orig = results_by_idx[orig_idx]
            precomputed = ExtractionResult(
                claims=orig.claims,
                model_used=orig.model_used,
                used_fallback=orig.used_fallback,
                from_cache=True,
            )
            results_by_idx[idx] = self.screen_item(
                items[idx],
                use_llm=use_llm,
                verify=False,
                bypass_cache=bypass_cache,
                precomputed_ext=precomputed,
                progress_callback=progress_callback,
            )

        results = [results_by_idx[i] for i in range(len(items))]

        # Cross-item coordination detection
        coord_summary = detect_coordination(items, results)

        # Optional concurrent verification across items + final disposition
        if verify:
            def _verify_and_dispose(res: ScreenResult) -> None:
                self._verify_single_result(res, bypass_cache=bypass_cache)
                _apply_disposition(res)
                if progress_callback is not None:
                    try:
                        progress_callback(res.item_id, "verify", res.status.value)
                    except Exception:
                        pass

            if len(results) <= 1 or self._max_workers == 1:
                for res in results:
                    _verify_and_dispose(res)
            else:
                with ThreadPoolExecutor(max_workers=min(self._max_workers, len(results))) as pool:
                    list(pool.map(_verify_and_dispose, results))

        counts = {s.value: 0 for s in ScreenStatus}
        injection_count = 0
        llm_count = 0
        cache_count = 0
        fallback_count = 0
        usable_count = 0
        unverified_count = 0
        scenario_count = 0
        excluded_count = 0

        for res in results:
            counts[res.status.value] = counts.get(res.status.value, 0) + 1
            if res.tampered:
                injection_count += 1
            if res.llm_used:
                llm_count += 1
            if res.from_cache:
                cache_count += 1
            if res.used_fallback:
                fallback_count += 1
            usable_count += len(res.usable_claims)
            unverified_count += len(res.unverified_claims)
            scenario_count += len(res.scenario_candidates)
            excluded_count += len(res.excluded_claims)

        degradation_notice: str | None = None
        if verify and get_llm_client().is_strong_chain_exhausted():
            degradation_notice = "verification model unavailable, using deterministic rules only"

        audit = AuditLog(
            run_id=resolved_run_id,
            items=results,
            counts_by_status=counts,
            injection_count=injection_count,
            llm_count=llm_count,
            cache_count=cache_count,
            fallback_count=fallback_count,
            coordination_clusters=coord_summary.cluster_count,
            usable_claims_count=usable_count,
            unverified_claims_count=unverified_count,
            scenario_candidates_count=scenario_count,
            excluded_claims_count=excluded_count,
            degradation_notice=degradation_notice,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        if store:
            _AUDIT_STORE[resolved_run_id] = audit
        return audit
