"""Tier 1 Deterministic Recursive-Descent Rule Compiler (Rule Language §1.7)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from app.compiler.ast_validator import validate_and_build_rule
from app.compiler.keyword_registry import ALL_KNOWN_KEYWORDS
from app.models import CompiledRule

REASON_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\baccount\s+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bmule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bsocial\s+engineering\s+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bcard\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bdormant\s+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bno\s+fraud\s+reason\b", re.I), "NONE"),
]


@dataclass
class DeterministicParseResult:
    rule: Optional[CompiledRule]
    confidence: str  # "high", "low", "failed"
    notes: list[str]


def _protect_quotes_and_parens(text: str) -> tuple[str, dict[str, str]]:
    """Replace double-quoted strings, parenthetical glosses, and boundary 'or more/less' with placeholders."""
    store: dict[str, str] = {}
    out: list[str] = []
    i = 0
    n = len(text)
    q_idx = 0
    p_idx = 0
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if text[j] == '\\' and j + 1 < n:
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            if j < n and text[j] == '"':
                key = f"__Q{q_idx}__"
                q_idx += 1
                store[key] = text[i : j + 1]
                out.append(key)
                i = j + 1
                continue
        if ch == "(":
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            if depth == 0:
                key = f"__P{p_idx}__"
                p_idx += 1
                store[key] = text[i:j]
                out.append(key)
                i = j
                continue
        out.append(ch)
        i += 1
    res = "".join(out)

    # Protect §1.7 boundary phrases "or more" / "or less" from boolean "or" splitting
    def _sub_ormore(m: re.Match[str]) -> str:
        k = f"__OM{len(store)}__"
        store[k] = m.group(0)
        return k

    res = re.sub(r"\bor\s+(?:more|less)\b", _sub_ormore, res, flags=re.I)
    return res, store


def _restore(text: str, store: dict[str, str]) -> str:
    res = text
    for _ in range(4):
        changed = False
        for k, v in store.items():
            if k in res:
                res = res.replace(k, v)
                changed = True
        if not changed:
            break
    return res


def _extract_stop_and_strip(text: str) -> tuple[str, Optional[bool]]:
    """Extract stop flag from fixed §1.7 outcome phrasing and return remaining text."""
    stop_true_patterns = [
        re.compile(
            r"(?:[,.;]?\s*(?:once\s+that\s+matches|if\s+it\s+matches|when\s+that\s+matches)?,?\s*(?:and\s+)?don['’]t\s+check\s+any\s+further\s+rules\.?)",
            re.I,
        ),
        re.compile(
            r"(?:[,.;]?\s*(?:once\s+that\s+matches)?,?\s*(?:and\s+)?do\s+not\s+check\s+any\s+further\s+rules\.?)",
            re.I,
        ),
    ]
    for pat in stop_true_patterns:
        m = pat.search(text)
        if m:
            cleaned = (text[: m.start()] + " " + text[m.end() :]).strip()
            return cleaned, True

    stop_false_patterns = [
        re.compile(
            r"(?:[,.;]?\s*(?:once\s+that\s+matches|if\s+it\s+matches|when\s+that\s+matches)?,?\s*(?:and\s+)?keep\s+checking\s+the\s+rest\.?)",
            re.I,
        ),
    ]
    for pat in stop_false_patterns:
        m = pat.search(text)
        if m:
            cleaned = (text[: m.start()] + " " + text[m.end() :]).strip()
            return cleaned, False

    return text, None


def _extract_outcome_fields(outcome_text: str) -> tuple[Optional[str], Optional[str], bool]:
    decision: Optional[str] = None
    if re.search(r"\bdecline\b", outcome_text, re.I):
        decision = "DECLINE"
    elif re.search(r"\bhold\b", outcome_text, re.I):
        decision = "HOLD"
    elif re.search(r"\bapprove\b", outcome_text, re.I):
        decision = "APPROVE"

    reason: Optional[str] = None
    for pat, code in REASON_PATTERNS:
        if pat.search(outcome_text):
            reason = code
            break

    freeze = bool(re.search(r"\bfreeze\s+the\s+account\b", outcome_text, re.I))
    return decision, reason, freeze


def _split_condition_and_outcome(text: str) -> tuple[str, str]:
    """Separate condition clause from outcome clause (either outcome-first or condition-first)."""
    protected, store = _protect_quotes_and_parens(text)

    # Pattern A: "If <cond>, then <outcome>" or "If <cond>, <decision> it ..."
    m_if = re.match(r"^\s*(?:if|when)\s+(.+)$", protected, re.I | re.S)
    if m_if:
        body = m_if.group(1)
        m_then = re.search(r",?\s+then\s+(.+)$", body, re.I | re.S)
        if m_then:
            cond_p = body[: m_then.start()].strip(" ,.;")
            out_p = m_then.group(1).strip(" ,.;")
            return _restore(cond_p, store), _restore(out_p, store)
        m_act = re.search(r",\s*((?:approve|hold|decline)\s+it\b.+)$", body, re.I | re.S)
        if m_act:
            cond_p = body[: m_act.start()].strip(" ,.;")
            out_p = m_act.group(1).strip(" ,.;")
            return _restore(cond_p, store), _restore(out_p, store)

    # Pattern B: Outcome first: "Decline it as ... when/if <cond>"
    m_first = re.match(
        r"^\s*((?:approve|hold|decline)\s+it\b.+?)\s+(?:when|if)\s+(.+)$",
        protected,
        re.I | re.S,
    )
    if m_first:
        out_p = m_first.group(1).strip(" ,.;")
        cond_p = m_first.group(2).strip(" ,.;")
        return _restore(cond_p, store), _restore(out_p, store)

    return text, text


def _parse_typed_literal(raw: str) -> tuple[Any, bool]:
    """Parse strict JSON literal according to §1.7 (exact digits, quoted strings, bools, explicit type tags)."""
    s = raw.strip().rstrip(".,;")
    m_num = re.match(r"^the\s+number\s+(-?\d+)\b", s, re.I)
    if m_num:
        return int(m_num.group(1)), True
    m_str = re.match(r'^the\s+string\s+"((?:[^"\\]|\\.)*)"', s, re.I)
    if m_str:
        return m_str.group(1).replace('\\"', '"').replace("\\\\", "\\"), True
    m_bool = re.match(r"^(?:the\s+boolean\s+)?(true|false)\b", s, re.I)
    if m_bool:
        return m_bool.group(1).lower() == "true", True
    if re.match(r"^null\b", s, re.I):
        return None, True
    m_q = re.match(r'^"((?:[^"\\]|\\.)*)"$', s)
    if m_q:
        return m_q.group(1).replace('\\"', '"').replace("\\\\", "\\"), True
    m_int = re.match(
        r"^(-?\d+)(?:\s*(?:taka|minutes?|days?|times?|hours?|%|percent)(?:\s+of\s+.+)?)?$",
        s,
        re.I,
    )
    if m_int:
        return int(m_int.group(1)), True
    return s, False


def _extract_quoted_list(s: str) -> list[Any]:
    items: list[Any] = []
    token_pat = re.compile(
        r'the\s+string\s+"((?:[^"\\]|\\.)*)"'
        r"|the\s+number\s+(-?\d+)"
        r'|"((?:[^"\\]|\\.)*)"'
        r"|\b(true|false)\b"
        r"|(?<![A-Za-z0-9_])(-?\d+)(?![A-Za-z0-9_])",
        re.I,
    )
    for m in token_pat.finditer(s):
        if m.group(1) is not None:
            items.append(m.group(1).replace('\\"', '"').replace("\\\\", "\\"))
        elif m.group(2) is not None:
            items.append(int(m.group(2)))
        elif m.group(3) is not None:
            items.append(m.group(3).replace('\\"', '"').replace("\\\\", "\\"))
        elif m.group(4) is not None:
            items.append(m.group(4).lower() == "true")
        elif m.group(5) is not None:
            items.append(int(m.group(5)))
    return items


def _detect_window_minutes(text_low: str) -> Optional[int]:
    m = re.search(r"\bin\s+the\s+(\d+)\s+minutes?\s+before\b", text_low)
    if m:
        return int(m.group(1))
    m2 = re.search(r"\b(?:last|past)\s+(\d+)\s+minutes?\b", text_low)
    if m2:
        return int(m2.group(1))
    return None


def _detect_include_current(text_low: str) -> bool:
    if re.search(
        r"\b(?:including\s+this|current\s+event\s+also\s+counts|counting\s+this|with\s+this\s+one\s+included)\b",
        text_low,
    ):
        return True
    return False


def _strip_non_threshold_phrases(clause: str) -> str:
    """Remove window phrases ('in the 10 minutes before this event') and filter numbers ('of 100 Taka or less', 'of at least 10000 Taka') before scanning threshold numbers."""
    s = re.sub(
        r"\bin\s+the\s+\d+\s+minutes?\s+before\s+(?:this\s+(?:one|event)|it)(?:\s*\([^)]*\))?",
        " ",
        clause,
        flags=re.I,
    )
    s = re.sub(r"\b(?:last|past)\s+\d+\s+minutes?\b", "", s, flags=re.I)
    # Remove filter clauses embedded inside feature descriptions
    s = re.sub(r"\bof\s+100\s+taka\s+or\s+less\b", "", s, flags=re.I)
    s = re.sub(r"\bof\s+at\s+least\s+10000(?:\s+taka)?\b", "", s, flags=re.I)
    return s


def _resolve_feature_or_fact(clause: str) -> tuple[Optional[str], Optional[str], Any, bool]:
    """Match a single atomic leaf clause to (fact, op, value, high_conf)."""
    c = clause.strip(" ,.;")
    low = c.lower()

    # 1. Special empty-list value phrases
    if "empty list of values" in low:
        op = "not_in" if ("none of" in low or "not one of" in low) else "in"
        fact_guess = _match_fact_only(c)
        if fact_guess:
            return fact_guess, op, [], True

    # 2. Direct boolean idioms (built-in & event)
    if re.search(
        r"payee\s+(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+before",
        low,
    ) or re.search(r"never\s+paid\s+this\s+payee\s+before", low):
        if "the number" in low or "the string" in low or "sum" in low or "total" in low:
            pass
        else:
            return "counterparty.is_new", "eq", True, True
    if re.search(r"whether\s+the\s+payee\s+is\s+new", low):
        op, val, ok = _extract_op_and_value(c)
        if ok:
            return "counterparty.is_new", op, val, True
    if re.search(
        r"payee\s+(?:is\s+)?(?:a\s+)?confirmed\s+(?:fraud|as\s+a\s+fraudster)|confirmed\s+(?:this\s+payee\s+)?as\s+a\s+fraudster",
        low,
    ):
        if re.search(r"\bnot\b", low) and "is not equal to" not in low:
            return "counterparty.confirmed_fraud", "eq", False, True
        return "counterparty.confirmed_fraud", "eq", True, True
    if re.search(
        r"\b(?:made\s+(?:from|in)|matches)\s+(?:the\s+customer['’]s\s+)?home\s+(?:city|district|location|geo)\b",
        low,
    ):
        return "txn.geo_is_home", "eq", True, True
    if re.search(
        r"\boutside\s+(?:the\s+customer['’]s\s+)?home\s+(?:city|district|location|geo)\b|not\s+(?:the\s+customer['’]s\s+)?home\s+(?:city|district|location|geo)\b",
        low,
    ):
        return "txn.geo_is_home", "eq", False, True

    # 3. Direct enum idioms (segment, age_band, rail, entry_mode, event.type)
    if re.search(r"\bsent\s+(?:by|over|via)\s+(npsb|beftn|rtgs|internal)\b", low):
        m = re.search(r"\bsent\s+(?:by|over|via)\s+(npsb|beftn|rtgs|internal)\b", low)
        return "event.rail", "eq", m.group(1).upper(), True
    if re.search(r"\b(?:customer\s+is\s+)?(?:an?\s+)?elderly\s+customer\b|\bsegment\s+is\s+elderly\b", low):
        return "event.customer.segment", "eq", "ELDERLY", True
    if re.search(r"\b(?:customer\s+is\s+)?(?:a\s+)?student\b", low) and "segment" not in low:
        return "event.customer.segment", "eq", "STUDENT", True
    if re.search(r'\baged\s+60\s+or\s+more\b|\bage\s+band\s+is\s+"?60\+"?', low):
        return "event.customer.age_band", "eq", "60+", True
    if re.search(r"\bcard\s+was\s+used\s+online\b|\bonline\s+card\s+payment\b", low):
        return "event.entry_mode", "eq", "ONLINE", True
    if re.search(r"\bat\s+a\s+point\s+of\s+sale\b|\bpos\s+card\s+payment\b", low):
        return "event.entry_mode", "eq", "POS", True

    # 4. General operator + value + fact matching
    op, val, op_ok = _extract_op_and_value(c)
    fact = _match_fact_only(c)
    if fact and op_ok:
        return fact, op, val, (fact in ALL_KNOWN_KEYWORDS or fact.startswith("unknown."))

    return None, None, None, False


def _extract_op_and_value(clause: str) -> tuple[str, Any, bool]:
    low = clause.lower()

    # is_missing
    if re.search(r"\bis\s+missing\s+or\s+null\b|\bis\s+missing\b", low):
        return "is_missing", None, True

    # contains_any
    m_ca = re.search(r"contains\s+any\s+of\s+these(?:,\s*ignoring\s+case)?:\s*(.+)$", clause, re.I)
    if m_ca:
        vals = _extract_quoted_list(m_ca.group(1))
        return "contains_any", vals, True

    # in / not_in
    m_nin = re.search(r"\bis\s+none\s+of(?:\s+these)?:?\s*(.+)$", clause, re.I)
    if m_nin:
        if "empty list" in m_nin.group(1).lower():
            return "not_in", [], True
        vals = _extract_quoted_list(m_nin.group(1))
        if vals:
            return "not_in", vals, True

    m_in = re.search(r"\bis\s+one\s+of(?:\s+these)?:?\s*(.+)$", clause, re.I)
    if m_in:
        if "empty list" in m_in.group(1).lower():
            return "in", [], True
        vals = _extract_quoted_list(m_in.group(1))
        if vals:
            return "in", vals, True

    # neq
    m_neq = re.search(r"(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)$", clause, re.I)
    if m_neq:
        val, ok = _parse_typed_literal(m_neq.group(1))
        if ok:
            return "neq", val, True

    # Explicit typed equality: "equals the number 1", "is the string "7000""
    m_eq_typed = re.search(
        r"(?:equals|is\s+equal\s+to|is)\s+(the\s+(?:number|string|boolean)\s+.+)$", clause, re.I
    )
    if m_eq_typed:
        val, ok = _parse_typed_literal(m_eq_typed.group(1))
        if ok:
            return "eq", val, True

    cleaned = _strip_non_threshold_phrases(clause)

    m_gte1 = re.search(
        r"(-?\d+)\s*(?:taka|minutes?\s+ago|minutes?|days?\s+ago|days?|times?|%|percent)?\s+or\s+more\b",
        cleaned,
        re.I,
    )
    if m_gte1:
        return "gte", int(m_gte1.group(1)), True
    m_gte2 = re.search(r"\bat\s+least\s+(-?\d+)\b", cleaned, re.I)
    if m_gte2:
        return "gte", int(m_gte2.group(1)), True

    m_lte1 = re.search(
        r"(-?\d+)\s*(?:taka|minutes?\s+ago|minutes?|days?\s+ago|days?|times?|%|percent)?\s+or\s+less\b",
        cleaned,
        re.I,
    )
    if m_lte1:
        return "lte", int(m_lte1.group(1)), True
    m_lte2 = re.search(r"\bno\s+more\s+than\s+(-?\d+)\b", cleaned, re.I)
    if m_lte2:
        return "lte", int(m_lte2.group(1)), True

    m_gt = re.search(r"\bmore\s+than\s+(-?\d+)\b", cleaned, re.I)
    if m_gt:
        return "gt", int(m_gt.group(1)), True

    m_lt = re.search(r"\bless\s+than\s+(-?\d+)\b", cleaned, re.I)
    if m_lt:
        return "lt", int(m_lt.group(1)), True

    # Standard equality (prefer last 'is'/'equals' so 'this event ... is ...' works cleanly)
    m_eq = re.search(r"(?:equals|is\s+equal\s+to|\bis\b)\s+((?:\"[^\"]*\"|true|false|null|-?\d+).*)$", cleaned, re.I)
    if m_eq:
        val, ok = _parse_typed_literal(m_eq.group(1))
        if ok:
            return "eq", val, True

    return "", None, False


def _match_fact_only(clause: str) -> Optional[str]:
    low = clause.lower()
    win = _detect_window_minutes(low)
    inc = _detect_include_current(low)

    # --- 1. Latest memo / reset method / new_device (check BEFORE generic event names!) ---
    if re.search(r"\b(?:last|latest)\b", low) and "memo" in low:
        if "outgoing" in low or "cash-out" in low or "cashout" in low:
            return "f.last_out_memo"
        return "f.last_memo"
    if re.search(r"\bnew\s+device\b", low):
        return "f.new_device"
    if re.search(r"\bpassword\s+reset\s+method\b|\b(?:last|latest)\s+(?:password\s+)?reset\s+method\b", low):
        return "f.last_reset_method"

    # --- 2. Time-since features ---
    if re.search(r"\bsim\b.*\bswap", low):
        return "f.mins_since_sim_swap"
    if re.search(r"\bdevice\s+(?:was\s+)?chang|\bchanged\s+(?:their\s+)?device\b", low):
        return "f.mins_since_device_change"
    if re.search(r"\bpassword\b.*\breset\b|\breset\b.*\bpassword\b", low):
        return "f.mins_since_reset"
    if re.search(r"\badded\b.*\bbeneficiary\b|\bbeneficiary\b.*\badd", low):
        return "counterparty.mins_since_beneficiary_add"

    # --- 3. Failed logins ---
    if re.search(r"\bfailed\s+(?:to\s+log\s*in|logins?)\b", low):
        if "same device" in low or "this device" in low:
            return "f.dev_fail_30m" if win == 30 else f"unknown.dev_fail_{win}m"
        if win is None:
            return "f.mins_since_fail"
        if win == 25:
            return "f.failed_25m"
        if win in (20, 30, 45, 60):
            return f"f.failed_logins_{win}m"
        return f"unknown.failed_logins_{win}m"

    # --- 4. Successful login mins_since ---
    if re.search(r"\blast\s+successful\s+login\b|\bsucceeded\s+in\s+logging\s+in\b", low):
        return "f.mins_since_login"

    # --- 5. Percentage of monthly avg (check BEFORE generic 'average monthly outgoing'!) ---
    if re.search(
        r"\b(?:percent|percentage)\b.*\baverage\s+monthly\b|\bmonthly\s+average\s+percentage\b",
        low,
    ):
        return "txn.amount_pct_of_monthly_avg"

    # --- 6. Outgoing payments (all 4 kinds) ---
    if re.search(r"\boutgoing\s+payments?\b", low):
        if re.search(r"\b(?:sum|total\s+amount|total\s+taka|total\s+value)\b", low):
            if win == 30 and inc:
                return "f.out_sum_30m_inc"
            if win in (15, 30, 60, 90) and not inc:
                return f"f.out_sum_{win}m"
            return f"unknown.out_sum_{win}m"
        if win is None:
            return "f.mins_since_out"
        if win == 60:
            return "f.out_cnt_60m"
        if win in (10, 15, 20, 25, 30):
            return f"f.out_count_{win}m"
        return f"unknown.out_count_{win}m"

    # --- 7. Card features ---
    if re.search(r"\bcard\s+payments?\b", low):
        if re.search(r"\b(?:100\s+taka\s+or\s+less|at\s+most\s+100|small\s+card)\b", low):
            return "f.small_card_10m" if win == 10 else f"unknown.small_card_{win}m"
        if re.search(r"\b(?:largest|maximum|max)\b", low):
            if win == 120 and inc:
                return "f.card_max_120m"
            if win == 30 and not inc:
                return "f.card_max_30m"
            return f"unknown.card_max_{win}m"
        if win == 5:
            return "f.card_cnt_5m"
        if win == 10:
            return "f.card_count_10m"
        if win == 15:
            return "f.card_txn_15m"
        if win == 30:
            return "f.card_30m"
        if win is not None:
            return f"unknown.card_{win}m"

    # --- 8. Device distinct / big (check before MFS cash-outs since dev_big mentions MFS cash-outs) ---
    if re.search(r"\b(?:different|distinct)\s+devices?\b", low):
        return "f.devices_60m" if win == 60 else f"unknown.devices_{win}m"
    if re.search(r"\b(?:different|distinct)\s+customers?\b", low) and "device" in low:
        return "f.dev_people_60m" if win == 60 else f"unknown.dev_people_{win}m"
    if re.search(r"\b10000\b", low) and "device" in low and win is not None:
        return "f.dev_big_60m" if win == 60 else f"unknown.dev_big_{win}m"

    # --- 9. MFS cashout & agent features ---
    if re.search(r"\b(?:different|distinct)\s+(?:mfs\s+)?agents?\b", low):
        return "f.agents_90m" if win == 90 else f"unknown.agents_{win}m"
    if re.search(r"\bmfs\s+cash-?outs?\b", low):
        if re.search(r"\b(?:different|distinct)\s+(?:mfs\s+)?agents?\b", low):
            return "f.agents_90m" if win == 90 else f"unknown.agents_{win}m"
        if re.search(r"\b(?:largest|maximum|max)\b", low):
            return "f.cash_max_45m" if win == 45 else f"unknown.cash_max_{win}m"
        if win == 60 and "customer" in low:
            return "f.cash_count_60m"
        if win == 10 and "account" in low:
            return "f.cashouts_10m"
        if win is not None:
            return f"unknown.cashouts_{win}m"

    # --- 10. Bill pay features ---
    if re.search(r"\bbill\s+payments?\b", low) and win is not None:
        return "f.bills_20m" if win == 20 else f"unknown.bills_{win}m"

    # --- 11. Payee / mule sender counts ---
    if re.search(r"\b(?:different|distinct)\s+(?:sender\s+)?accounts?\b", low) and re.search(
        r"\bsame\s+payee\b|\bthis\s+payee\b", low
    ):
        if win == 15 and inc:
            return "f.senders_15m"
        if win == 30 and inc:
            return "f.cp_senders_30m"
        if win == 60:
            return "f.senders_to_cp_60m" if inc else "f.payers_60m"
        return f"unknown.senders_{win}m"

    # --- 12. Transfer sum / max ---
    if re.search(r"\b(?:largest|maximum|max)\b", low) and "transfer" in low and win is not None:
        return "f.tr_max_60m" if win == 60 else f"unknown.tr_max_{win}m"
    if re.search(r"\b(?:sum|total)\b", low) and "never paid" in low and win is not None:
        return "f.out_new_sum_90m" if win == 90 else f"unknown.out_new_sum_{win}m"
    if re.search(r"\b(?:sum|total)\b", low) and "login" in low and "transfer" in low and win is not None:
        return "f.cust_amt_60m" if win == 60 else f"unknown.cust_amt_{win}m"

    # --- 13. Built-in facts ---
    if re.search(r"\b(?:available\s+balance|could\s+still\s+spend|account['’]s?\s+balance)\b", low):
        return "account.balance"
    if re.search(r"\b(?:hour\s+in\s+dhaka|dhaka\s+hour|hour\s+of\s+the\s+day|clock\s+in\s+dhaka)\b", low):
        return "txn.hour"
    if re.search(r"\bdays?\s+ago\b.*\bfirst\s+paid\b|\bfirst\s+seen\s+days\b", low):
        return "counterparty.first_seen_days"

    # --- 14. Event fields ---
    if re.search(r"\b(?:the\s+)?memo\b", low):
        return "event.memo"
    if re.search(r"\b(?:the\s+|this\s+payment['’]s\s+)?amount\b", low):
        return "event.amount"
    if re.search(r"\brail\b", low):
        return "event.rail"
    if re.search(r"\bsegment\b", low):
        return "event.customer.segment"
    if re.search(r"\bage\s+band\b", low):
        return "event.customer.age_band"
    if re.search(r"\baccount\s+age\b|\bopened\b.*\bdays\b", low):
        return "event.customer.account_age_days"
    if re.search(r"\blast\s+active\b|\binactive\b.*\bdays\b", low):
        return "event.customer.last_active_days"
    if re.search(r"\baverage\s+monthly\s+outgoing\b", low):
        return "event.customer.avg_monthly_out"
    if re.search(r"\bhome\s+(?:city|district|geo)\b", low):
        return "event.customer.home_geo"
    if re.search(r"\bmerchant['’]?s?\s+country\b", low):
        return "event.merchant.country"
    if re.search(r"\bmerchant['’]?s?\s+category\b", low):
        return "event.merchant.category"
    if re.search(r"\bmerchant['’]?s?\s+id\b", low):
        return "event.merchant.id"
    if re.search(r"\bbiller\s+category\b|\bkind\s+of\s+bill\b", low):
        return "event.biller_category"
    if re.search(r"\bentry\s+mode\b", low):
        return "event.entry_mode"
    if re.search(r"\bpayee['’]?s?\s+bank\b", low):
        return "event.counterparty.bank"
    if re.search(r"\bpayee['’]?s?\s+name\b", low):
        return "event.counterparty.name"
    if re.search(r"\bpayee['’]?s?\s+account\b", low):
        return "event.counterparty.account_id"
    if re.search(r"\bevent\s+type\b", low):
        return "event.type"
    if re.search(r"\b(?:city|district|location)\s+where\s+this\s+event\b", low):
        return "event.geo"
    if re.search(r"\b(?:risk\s+score|credit\s+score|fraud\s+score)\b", low):
        return "unknown.risk_score"

    return None


def _parse_condition_tree(cond_text: str) -> tuple[Optional[dict[str, Any]], bool]:
    """Recursively parse §1.7 boolean expressions into condition AST."""
    raw = cond_text.strip(" ,.;")
    low = raw.lower()

    # Empty groups
    if "empty list of conditions" in low:
        if "all of" in low or "always true" in low:
            return {"all": []}, True
        if "any" in low or "never true" in low:
            return {"any": []}, True

    protected, store = _protect_quotes_and_parens(raw)

    # Negation wrapper: only wrap whole clause if no outer ", and " / ", or " follows
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", protected, re.I | re.S)
    if m_not and not re.search(r",\s+(?:and|or)\s+", m_not.group(1), re.I):
        inner, ok = _parse_condition_tree(_restore(m_not.group(1), store))
        if inner is not None:
            return {"not": inner}, False  # Route negated rules to LLM verify in hybrid mode
        return None, False

    # Explicit group prefixes:
    m_all_hdr = re.match(
        r"^(?:(?:two|three|four|five|\d+)\s+things\s+(?:come\s+together|hold|are\s+true)|all\s+of\s+these(?:\s+hold)?):\s*(.+)$",
        protected,
        re.I | re.S,
    )
    if m_all_hdr:
        parts = _split_list_items(m_all_hdr.group(1), conj="and")
        children = []
        all_ok = True
        for p in parts:
            node, ok = _parse_condition_tree(_restore(p, store))
            if node is None:
                return None, False
            children.append(node)
            all_ok = all_ok and ok
        return {"all": children}, all_ok

    m_any_hdr = re.match(
        r"^(?:any\s+one\s+of\s+these|any\s+of\s+these|at\s+least\s+one\s+of\s+these):\s*(.+)$",
        protected,
        re.I | re.S,
    )
    if m_any_hdr:
        parts = _split_list_items(m_any_hdr.group(1), conj="or")
        children = []
        all_ok = True
        for p in parts:
            node, ok = _parse_condition_tree(_restore(p, store))
            if node is None:
                return None, False
            children.append(node)
            all_ok = all_ok and ok
        return {"any": children}, all_ok

    # "either A or B" (only when no outer ", and " or "and on top of" follows)
    m_either = re.match(r"^either\s+(.+?)\s+or\s+(.+)$", protected, re.I | re.S)
    if m_either and not re.search(r"(?:,\s+and\s+|\band\s+on\s+top\s+of\b)", protected, re.I):
        a_node, a_ok = _parse_condition_tree(_restore(m_either.group(1), store))
        b_node, b_ok = _parse_condition_tree(_restore(m_either.group(2), store))
        if a_node is not None and b_node is not None:
            return {"any": [a_node, b_node]}, False  # Complex grouping -> verify via LLM in hybrid

    # "both A and B" (only when no outer ", or " follows)
    m_both = re.match(r"^both\s+(.+?)\s+and\s+(.+)$", protected, re.I | re.S)
    if m_both and not re.search(r",\s+or\s+", protected, re.I):
        a_node, a_ok = _parse_condition_tree(_restore(m_both.group(1), store))
        b_node, b_ok = _parse_condition_tree(_restore(m_both.group(2), store))
        if a_node is not None and b_node is not None:
            return {"all": [a_node, b_node]}, False  # Complex grouping -> verify via LLM in hybrid

    # Top-level ", or " between two clauses
    if ", or " in protected.lower() and not re.match(r"^either\b", protected, re.I):
        or_parts = re.split(r",\s+or\s+", protected, flags=re.I)
        if len(or_parts) > 1:
            children = []
            all_ok = True
            for p in or_parts:
                node, ok = _parse_condition_tree(_restore(p, store))
                if node is None:
                    return None, False
                children.append(node)
                all_ok = all_ok and ok
            return {"any": children}, all_ok

    # Top-level conjunctions: ", and on top of both of those " or ", and " or bare " and " between two full clauses
    and_parts = _split_top_level_and(protected)
    if len(and_parts) > 1:
        children = []
        all_ok = True
        for p in and_parts:
            node, ok = _parse_condition_tree(_restore(p, store))
            if node is None:
                return None, False
            children.append(node)
            all_ok = all_ok and ok
        return {"all": children}, all_ok

    # Atomic leaf
    fact, op, val, ok = _resolve_feature_or_fact(_restore(protected, store))
    if fact is None:
        return None, False
    leaf: dict[str, Any] = {"fact": fact, "op": op}
    if op != "is_missing":
        leaf["value"] = val
    return leaf, ok


def _split_top_level_and(protected: str) -> list[str]:
    """Split on top-level conjunctions without breaking 'either ... or ...' or 'login and transfer'."""
    s = re.sub(
        r",?\s+and\s+on\s+top\s+of\s+(?:both|all)\s+of\s+those\s+",
        " __SPLIT_AND__ ",
        protected,
        flags=re.I,
    )
    s = re.sub(r",\s+and\s+", " __SPLIT_AND__ ", s, flags=re.I)
    if "__SPLIT_AND__" in s:
        return [p.strip(" ,") for p in s.split("__SPLIT_AND__") if p.strip(" ,")]
    # Also support bare " and " when not preceded by "both " and not "login and transfer"
    if not re.match(r"^both\b", protected, re.I) and " and " in protected.lower():
        if not re.search(r"\blogin\s+and\s+transfer\b", protected, re.I):
            parts = re.split(r"\s+and\s+", protected, flags=re.I)
            if len(parts) > 1:
                return [p.strip(" ,") for p in parts if p.strip(" ,")]
    return [protected]


def _split_list_items(protected_list: str, conj: str) -> list[str]:
    """Split a spoken list like 'A, B, and either C or D' into ['A', 'B', 'either C or D']."""
    s = re.sub(rf",\s+{conj}\s+", " __ITEM__ ", protected_list, flags=re.I)
    parts: list[str] = []
    for chunk in s.split("__ITEM__"):
        c2 = re.sub(r",\s+ignoring\s+case", " __IGNCASE__ ", chunk, flags=re.I)
        for sub in c2.split(","):
            sub_clean = sub.replace("__IGNCASE__", ", ignoring case").strip(" ,.;")
            if sub_clean:
                parts.append(sub_clean)
    return parts


def parse_rule_deterministic(raw_rule: dict[str, Any]) -> DeterministicParseResult:
    """Attempt Tier 1 deterministic compilation of one rule dict."""
    text = raw_rule["text"]
    notes: list[str] = []

    body, stop_flag = _extract_stop_and_strip(text)
    if stop_flag is None:
        return DeterministicParseResult(None, "failed", ["Could not determine stop flag"])

    cond_text, outcome_text = _split_condition_and_outcome(body)
    decision, reason, freeze = _extract_outcome_fields(outcome_text)
    if decision is None or reason is None:
        return DeterministicParseResult(
            None, "failed", [f"Missing outcome fields: decision={decision}, reason={reason}"]
        )

    when_ast, tree_confident = _parse_condition_tree(cond_text)
    if when_ast is None:
        return DeterministicParseResult(None, "failed", ["Condition tree parse failed"])

    compiled_obj = {
        "when": when_ast,
        "then": {
            "decision": decision,
            "reason": reason,
            "freeze": freeze if decision == "DECLINE" else False,
        },
        "stop": stop_flag,
    }
    try:
        rule_obj = validate_and_build_rule(raw_rule, compiled_obj, compiler_tier="deterministic")
    except Exception as exc:
        return DeterministicParseResult(None, "failed", [f"AST validation failed: {exc}"])

    # Conservative hybrid confidence gate:
    # Only single-leaf or flat single-operator ALL rules with zero ambiguous grouping/boolean keywords
    # get confidence="high". Any nested/mixed/negated/spoken-group rule gets confidence="low"
    # so hybrid mode verifies it with Gemini (while keeping rule_obj as exact offline fallback).
    protected_cond, _ = _protect_quotes_and_parens(cond_text)
    has_complex_syntax = bool(re.search(
        r"\b(?:either|both|not\s+the\s+case|any\s+(?:one\s+)?of\s+these|all\s+of\s+these|things\s+(?:come\s+together|hold|are\s+true)|on\s+top\s+of|empty\s+list)\b",
        protected_cond,
        re.I,
    ))
    has_or = bool(re.search(r"\bor\b", protected_cond, re.I))
    has_and = bool(re.search(r"\band\b", protected_cond, re.I))
    has_mixed_bool = has_or and has_and

    def _is_flat_ast(node: dict[str, Any]) -> bool:
        if "fact" in node:
            return True
        if "all" in node:
            return all(isinstance(c, dict) and "fact" in c for c in node["all"])
        return False

    if not tree_confident or has_complex_syntax or has_mixed_bool or not _is_flat_ast(when_ast):
        confidence = "low"
        notes.append("Complex/nested boolean structure routed for Tier-2 LLM verification")
    else:
        confidence = "high"
    return DeterministicParseResult(rule_obj, confidence, notes)
