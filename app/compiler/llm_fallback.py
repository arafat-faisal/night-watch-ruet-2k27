"""Tier 2 Batched Async Google AI Studio Waterfall Compiler with Token-Bucket Rate Limiting."""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import deque
from typing import Any, Optional

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore

from app.compiler.ast_validator import validate_and_build_rule
from app.compiler.keyword_registry import (
    BUILTIN_FACT_KEYWORDS,
    EVENT_FIELD_KEYWORDS,
    FEATURE_SPECS,
)
from app.models import CompiledRule
from app.telemetry import telemetry

DEFAULT_MODELS = [
    ("gemini-3.5-flash-lite", 14),
    ("gemini-3.1-flash-lite", 14),
    ("gemma-4-31b-it", 28),
    ("gemini-3.8-flash", 4),
    ("gemini-3.6-flash", 4),
]


def _build_system_prompt() -> str:
    feature_lines = []
    for name, s in sorted(FEATURE_SPECS.items()):
        inc_str = "INCLUDES current event" if s.include_current else "excludes current event"
        win_str = f"window={s.window_mins}m" if s.window_mins is not None else "no window (latest)"
        filt = f", filter={s.filter_kind}" if s.filter_kind else ""
        val = f", value={'.'.join(s.value_path)}" if s.value_path else ""
        feature_lines.append(
            f"- {name}: agg={s.agg}, types={sorted(s.event_types)}, key={'.'.join(s.key_path)}, {win_str}, {inc_str}{val}{filt}"
        )

    return f"""You are a deterministic compiler converting spoken English bank fraud rules into exact JSON ASTs for Night Watch.

OUTPUT FORMAT:
Return ONLY a valid JSON object: {{"rules": [ ... ]}}, where each item has:
{{
  "id": "<rule id>",
  "when": <condition>,
  "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": "ACCOUNT_TAKEOVER"|"MULE_ACTIVITY"|"SOCIAL_ENGINEERING_SCAM"|"CARD_TESTING"|"DORMANT_REACTIVATION"|"NONE", "freeze": true|false}},
  "stop": true|false
}}

CONDITION FORMS (max nesting 5):
- {{"fact": "<keyword>", "op": "<op>", "value": <val>}}  (for "is_missing", omit "value" or set null)
- {{"all": [<cond>, ...]}}
- {{"any": [<cond>, ...]}}
- {{"not": <cond>}}

CRITICAL RULES (Rule Language §1.4–§1.7):
1. Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
2. Boundaries: "X or more"/"at least X" -> gte; "X or less"/"no more than X" -> lte; "more than X" -> gt; "less than X" -> lt.
3. Strict JSON types: preserve exact literal type!
   - "whether the payee is new equals the number 1" -> {{"fact": "counterparty.is_new", "op": "eq", "value": 1}} (integer 1, NOT true!)
   - 'the amount equals the string "7000"' -> {{"fact": "event.amount", "op": "eq", "value": "7000"}} (string "7000", NOT 7000!)
4. Lists & Negation:
   - "is one of these: ..." -> op "in" with array; "is none of these: ..." -> op "not_in" with array (even for 1 element like ["BD"]!).
   - "is not equal to" / "is something other than" -> op "neq".
   - "it is not the case that ..." -> wrap in {{"not": ...}}.
   - "contains any of these, ignoring case: ..." -> op "contains_any" with array of exact strings (keep Bangla/Unicode/case verbatim!).
   - "one of an empty list of values" -> op "in", value []; "none of an empty list of values" -> op "not_in", value [].
   - "all of an empty list of conditions" -> {{"all": []}}; "any of an empty list of conditions" -> {{"any": []}}.
5. Undefined concepts / windows (INTENTIONAL TRAPS):
   - If a rule mentions a fact or time window NOT listed in the Keyword Table below (e.g., "risk score", or "outgoing payments in the 45 minutes before" when only 10/15/20/25/30/60 exist), NEVER map it to a wrong window and NEVER drop it — emit "unknown.<short_name>" as the fact name!
6. Include-current vs Exclude-current precision:
   - f.out_sum_30m (excludes current) vs f.out_sum_30m_inc (INCLUDES current)
   - f.payers_60m (excludes current) vs f.senders_to_cp_60m (INCLUDES current)
   - f.card_max_30m (excludes current) vs f.card_max_120m (INCLUDES current)
   - f.agents_90m, f.cp_senders_30m, f.senders_15m all INCLUDE current.
7. Enums:
   - event.customer.segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL
   - event.customer.age_band: "18-25", "26-35", "36-45", "46-59", "60+"
   - event.rail: NPSB, BEFTN, RTGS, INTERNAL
   - event.entry_mode: ONLINE, POS
   - event.type: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT

EVENT FIELDS:
{", ".join(sorted(EVENT_FIELD_KEYWORDS))}

BUILT-IN FACTS:
- account.balance: available balance of account_id just before this event (money-out)
- txn.hour: Dhaka clock hour 0-23 (money-out)
- txn.geo_is_home: whether geo equals customer.home_geo (boolean)
- txn.amount_pct_of_monthly_avg: floor(amount * 100 / max(1, avg_monthly_out))
- counterparty.is_new: transfer to payee never paid before, first_seen is null (boolean)
- counterparty.first_seen_days: calendar days in Dhaka since customer first paid payee
- counterparty.confirmed_fraud: analysts confirmed payee as fraudster (boolean)
- counterparty.mins_since_beneficiary_add: whole minutes since customer last added payee as beneficiary

FEATURES (ONLY these 49 exact keywords exist):
{chr(10).join(feature_lines)}

OUTCOME WORDS:
- "approve" -> APPROVE, "hold" -> HOLD, "decline" -> DECLINE
- "as an account takeover" -> ACCOUNT_TAKEOVER, "as mule activity" -> MULE_ACTIVITY, "as a social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "as card testing" -> CARD_TESTING, "as a dormant reactivation" -> DORMANT_REACTIVATION, "with no fraud reason" -> NONE
- "freeze the account" -> freeze: true (ONLY on DECLINE; otherwise false)
- If a rule is unparseable gibberish or lacks a valid condition/outcome, return {{"id": "<rule id>", "error": "UNPARSEABLE"}} instead of inventing an AST.
- "don't check any further rules" -> stop: true; "keep checking the rest" -> stop: false

EXAMPLES:
Input: [{{"id": "R-EX1", "text": "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."}}, {{"id": "R-EX2", "text": "If whether the payee is new equals the number 1, and the customer's risk score is 80 or more, hold it for the analysts with no fraud reason, and keep checking the rest."}}]
Output: {{"rules": [{{"id": "R-EX1", "when": {{"all": [{{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}, {{"fact": "counterparty.is_new", "op": "eq", "value": true}}, {{"any": [{{"fact": "event.amount", "op": "gte", "value": 50000}}, {{"fact": "f.out_count_10m", "op": "gte", "value": 1}}]}}]}}, "then": {{"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true}}, "stop": true}}, {{"id": "R-EX2", "when": {{"all": [{{"fact": "counterparty.is_new", "op": "eq", "value": 1}}, {{"fact": "unknown.risk_score", "op": "gte", "value": 80}}]}}, "then": {{"decision": "HOLD", "reason": "NONE", "freeze": false}}, "stop": false}}]}}

Return STRICT JSON only. No markdown fences, no prose."""


SYSTEM_PROMPT = _build_system_prompt()


class _ModelBucket:
    def __init__(self, model_id: str, rpm: int) -> None:
        self.model_id = model_id
        self.rpm = rpm
        self.timestamps: deque[float] = deque()
        self.cooldown_until: float = 0.0

    def available_now(self, now: float) -> bool:
        if now < self.cooldown_until:
            return False
        while self.timestamps and (now - self.timestamps[0]) >= 60.0:
            self.timestamps.popleft()
        return len(self.timestamps) < self.rpm

    def record_use(self, now: float) -> None:
        self.timestamps.append(now)

    def mark_rate_limited(self, now: float, seconds: float = 35.0) -> None:
        self.cooldown_until = now + seconds


class GeminiWaterfallCompiler:
    """Batched async compiler cascading across free Google AI Studio models."""

    def __init__(self) -> None:
        self.api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
        custom_models = os.getenv("GEMINI_MODELS", "").strip()
        if custom_models:
            self.buckets = [
                _ModelBucket(m.strip(), 12)
                for m in custom_models.split(",")
                if m.strip()
            ]
        else:
            self.buckets = [_ModelBucket(m, rpm) for m, rpm in DEFAULT_MODELS]
        self._client: Optional[Any] = None

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) and httpx is not None

    def _get_client(self) -> Any:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=2.0))
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def compile_batch(
        self,
        raw_rules: list[dict[str, Any]],
        deadline_monotonic: float,
    ) -> dict[str, CompiledRule]:
        """Compile a batch of rules in ONE API call; returns {rule_id: CompiledRule}."""
        if not self.enabled or not raw_rules:
            return {}

        user_payload = json.dumps(
            [{"id": r["id"], "text": r["text"]} for r in raw_rules],
            ensure_ascii=False,
        )
        raw_by_id = {r["id"]: r for r in raw_rules}

        prompt_text = f"Compile these rules into exact JSON ASTs:\n{user_payload}"
        error_feedback = ""

        for attempt in range(3):
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0.6:
                break

            now = time.monotonic()
            chosen: Optional[_ModelBucket] = None
            for b in self.buckets:
                if b.available_now(now):
                    chosen = b
                    break
            if chosen is None:
                telemetry.log("llm_all_buckets_saturated", rule_count=len(raw_rules))
                break

            chosen.record_use(now)
            full_prompt = (
                prompt_text
                if not error_feedback
                else f"{prompt_text}\n\nPREVIOUS ERROR TO FIX: {error_feedback}"
            )
            parsed_json, status_code = await self._call_gemini(
                chosen.model_id, full_prompt, min(remaining - 0.2, 4.5)
            )

            if status_code == 429:
                chosen.mark_rate_limited(time.monotonic(), 35.0)
                telemetry.log("llm_429_waterfall", model=chosen.model_id)
                continue
            if status_code in (404, 400):
                chosen.mark_rate_limited(time.monotonic(), 300.0)
                telemetry.log("llm_model_unavailable", model=chosen.model_id, status=status_code)
                continue
            if parsed_json is None:
                continue

            rules_list = parsed_json.get("rules") if isinstance(parsed_json, dict) else None
            if not isinstance(rules_list, list):
                error_feedback = 'Root must be {"rules": [...]}'
                continue

            compiled: dict[str, CompiledRule] = {}
            errors: list[str] = []
            for item in rules_list:
                rid = item.get("id") if isinstance(item, dict) else None
                if rid not in raw_by_id:
                    continue
                if item.get("error"):
                    errors.append(f"{rid}: {item['error']}")
                    continue
                try:
                    compiled[rid] = validate_and_build_rule(
                        raw_by_id[rid], item, compiler_tier=f"llm:{chosen.model_id}"
                    )
                except Exception as exc:
                    errors.append(f"{rid}: {exc}")

            if len(compiled) == len(raw_rules):
                return compiled
            if compiled and attempt == 2:
                return compiled
            error_feedback = "; ".join(errors) or "Missing some rule IDs in response"

        return {}

    async def _call_gemini(
        self,
        model_id: str,
        user_prompt: str,
        timeout_s: float,
    ) -> tuple[Optional[dict[str, Any]], int]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        is_gemma = model_id.startswith("gemma-")

        if is_gemma:
            payload: dict[str, Any] = {
                "contents": [{"role": "user", "parts": [{"text": f"{SYSTEM_PROMPT}\n\n{user_prompt}"}]}],
                "generationConfig": {"temperature": 0.0, "maxOutputTokens": 4096},
            }
        else:
            payload = {
                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": 0.0,
                    "responseMimeType": "application/json",
                    "maxOutputTokens": 4096,
                },
            }

        try:
            client = self._get_client()
            resp = await client.post(
                url,
                params={"key": self.api_key},
                json=payload,
                timeout=max(0.5, timeout_s),
            )
            if resp.status_code != 200:
                return None, resp.status_code
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:].strip()
            return json.loads(text), 200
        except Exception as exc:
            telemetry.log("llm_call_error", model=model_id, error=str(exc))
            return None, 500
