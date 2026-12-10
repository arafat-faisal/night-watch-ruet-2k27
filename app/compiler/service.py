"""Unified 3-Layer Rule Compiler Service (Cache -> Deterministic -> Batched Gemini Fallback)."""
from __future__ import annotations

import hashlib
import os
import re
import time
from typing import Any

from app.compiler.deterministic import parse_rule_deterministic
from app.compiler.llm_fallback import GeminiWaterfallCompiler
from app.models import CompiledRule, CompiledRuleset
from app.telemetry import telemetry


_OUTCOME_WORD_RE = re.compile(r"\b(approve|hold|decline)\b", re.IGNORECASE)


class CompilationFailedError(Exception):
    pass


class RuleCompilerService:
    """Compiles English rulesets using Layer 0 cache, Layer 1 deterministic parser, and Layer 2 LLM."""

    def __init__(self, llm_compiler: GeminiWaterfallCompiler | None = None) -> None:
        self.llm = llm_compiler or GeminiWaterfallCompiler()
        # Cache keyed by sha256(text) -> CompiledRule template (when/decision/reason/freeze/stop/refs/tier)
        self._cache: dict[str, CompiledRule] = {}
        # Modes: "hybrid" (default), "llm_first", "deterministic_only"
        self.mode: str = os.getenv("COMPILER_MODE", "hybrid").strip().lower()

    @staticmethod
    def _text_hash(text: str) -> str:
        return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

    @staticmethod
    def _clone_for_meta(template: CompiledRule, raw_meta: dict[str, Any], tier_override: str | None = None) -> CompiledRule:
        return CompiledRule(
            id=raw_meta["id"],
            priority=raw_meta["priority"],
            enabled=raw_meta["enabled"],
            when=template.when,
            decision=template.decision,
            reason=template.reason,
            freeze=template.freeze,
            stop=template.stop,
            referenced_facts=set(template.referenced_facts),
            compiler_tier=tier_override or template.compiler_tier,
        )

    async def compile_ruleset(self, raw_ruleset: dict[str, Any], timeout_budget_s: float = 6.2) -> CompiledRuleset:
        t0 = time.monotonic()
        deadline = t0 + timeout_budget_s

        compiled_by_id: dict[str, CompiledRule] = {}
        det_fallbacks: dict[str, CompiledRule] = {}
        needs_llm: list[dict[str, Any]] = []

        for raw_rule in raw_ruleset["rules"]:
            if not raw_rule["enabled"]:
                # Disabled rules are skipped completely (Rule Language §1.2)
                continue

            h = self._text_hash(raw_rule["text"])
            if h in self._cache:
                compiled_by_id[raw_rule["id"]] = self._clone_for_meta(
                    self._cache[h], raw_rule, tier_override=f"cache:{self._cache[h].compiler_tier}"
                )
                continue

            det_res = parse_rule_deterministic(raw_rule)
            if det_res.rule is not None:
                det_fallbacks[raw_rule["id"]] = det_res.rule

            if self.mode == "deterministic_only":
                if det_res.rule is not None:
                    self._cache[h] = det_res.rule
                    compiled_by_id[raw_rule["id"]] = det_res.rule
                else:
                    raise CompilationFailedError(f"Deterministic compile failed for {raw_rule['id']}: {det_res.notes}")
            elif self.mode == "llm_first" and self.llm.enabled:
                needs_llm.append(raw_rule)
            else:
                # hybrid mode
                if det_res.rule is not None and det_res.confidence == "high":
                    self._cache[h] = det_res.rule
                    compiled_by_id[raw_rule["id"]] = det_res.rule
                else:
                    if self.llm.enabled:
                        if det_res.rule is None and not _OUTCOME_WORD_RE.search(raw_rule["text"]):
                            raise CompilationFailedError(f"Unparseable rule {raw_rule['id']}: missing outcome word")
                        needs_llm.append(raw_rule)
                    elif det_res.rule is not None:
                        self._cache[h] = det_res.rule
                        compiled_by_id[raw_rule["id"]] = det_res.rule
                    else:
                        raise CompilationFailedError(f"Compile failed for {raw_rule['id']}: {det_res.notes}")

        # Batch compile all uncertain/LLM-routed rules in ONE single call
        if needs_llm:
            llm_results = (
                await self.llm.compile_batch(needs_llm, deadline_monotonic=deadline)
                if timeout_budget_s > 0.3
                else {}
            )
            for raw_rule in needs_llm:
                rid = raw_rule["id"]
                h = self._text_hash(raw_rule["text"])
                if rid in llm_results:
                    self._cache[h] = llm_results[rid]
                    compiled_by_id[rid] = llm_results[rid]
                elif rid in det_fallbacks:
                    # Graceful offline fallback if LLM rate-limited/timed out
                    self._cache[h] = det_fallbacks[rid]
                    compiled_by_id[rid] = det_fallbacks[rid]
                else:
                    raise CompilationFailedError(f"Both deterministic and LLM compilation failed for {rid}")

        final_rules = [compiled_by_id[r["id"]] for r in raw_ruleset["rules"] if r["enabled"]]
        elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
        telemetry.log(
            "ruleset_compiled",
            version=raw_ruleset["version"],
            enabled_rules=len(final_rules),
            tiers={r.id: r.compiler_tier for r in final_rules},
            elapsed_ms=elapsed_ms,
        )

        return CompiledRuleset(
            version=raw_ruleset["version"],
            default_decision=raw_ruleset["default"]["decision"],
            default_reason=raw_ruleset["default"]["reason"],
            rules=final_rules,
        )
