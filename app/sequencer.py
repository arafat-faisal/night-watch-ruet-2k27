"""Per-session out-of-order sequencer, anchored 1500ms gap timer, and idempotency engine."""
from __future__ import annotations

import asyncio
import copy
import time
from datetime import datetime
from typing import Any

from app.compiler.service import CompilationFailedError, RuleCompilerService
from app.ledger import _ack_response, process_event_on_session
from app.models import (
    AccountState,
    BufferedEntry,
    CompiledRuleset,
    HistoryEvent,
    ProcessedRecord,
    SessionState,
)
from app.telemetry import telemetry
from app.validator import canonical_event_payload, parse_dhaka_ts, validate_event


class NightWatchEngine:
    """Manages all isolated sessions, sequencing, concurrency, and compilation."""

    def __init__(self, compiler: RuleCompilerService | None = None) -> None:
        self.sessions: dict[str, SessionState] = {}
        self.compiler: RuleCompilerService = compiler or RuleCompilerService()
        self._start_locks: dict[str, asyncio.Lock] = {}

    async def handle_event(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        t0 = time.monotonic()
        deadline = t0 + 7.7
        # Step A: Stateless validation (400 errors NEVER mutate state or consume seq)
        ts_dt = validate_event(payload, self.sessions)

        session_id: str = payload["session_id"]
        seq: int = payload["seq"]
        etype: str = payload["type"]
        canon = canonical_event_payload(payload)

        if etype == "SESSION_START":
            status, body = await self._handle_session_start(session_id, payload, canon, ts_dt, deadline)
        else:
            session = self.sessions[session_id]
            status, body = await self._handle_session_event(session, seq, payload, canon, deadline)

        latency_ms = round((time.monotonic() - t0) * 1000, 2)
        telemetry.log(
            "event_decided",
            session_id=session_id,
            seq=seq,
            type=etype,
            status=status,
            decision=body.get("decision"),
            error=body.get("error"),
            matched_rules=body.get("matched_rules"),
            balance_after=body.get("balance_after"),
            latency_ms=latency_ms,
        )
        return status, body

    async def _await_with_deadline(
        self, fut: asyncio.Future, deadline: float
    ) -> tuple[int, dict[str, Any]]:
        """Await a shielded sequencer future without exceeding HTTP SLA; never cancels underlying work."""
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return 504, {"error": "REQUEST_TIMEOUT"}
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=remaining)
        except asyncio.TimeoutError:
            return 504, {"error": "REQUEST_TIMEOUT"}

    async def _handle_session_start(
        self,
        session_id: str,
        payload: dict[str, Any],
        canon: str,
        ts_dt: datetime,
        deadline: float,
    ) -> tuple[int, dict[str, Any]]:
        lock = self._start_locks.setdefault(session_id, asyncio.Lock())
        try:
            async with lock:
                if session_id in self.sessions:
                    session = self.sessions[session_id]
                    rec = session.processed.get(1)
                    if rec is not None:
                        if rec.canonical_payload == canon:
                            return rec.status, rec.body
                        return 409, {"error": "PAYLOAD_MISMATCH"}
                    return 409, {"error": "STALE_SEQ"}

                cfg = payload["config"]
                accounts = {
                    a["account_id"]: AccountState(
                        account_id=a["account_id"],
                        customer_id=a["customer_id"],
                        balance=a["balance"],
                    )
                    for a in cfg["accounts"]
                }

                raw_rules = cfg["rules"]
                budget_s = max(0.0, min(5.8, (deadline - 0.5) - time.monotonic()))
                try:
                    compiled_rs = await self.compiler.compile_ruleset(raw_rules, timeout_budget_s=budget_s)
                    status = 200
                    body = _ack_response()
                except CompilationFailedError as exc:
                    telemetry.log("compilation_failed", session_id=session_id, seq=1, detail=str(exc))
                    compiled_rs = CompiledRuleset(
                        version=raw_rules["version"],
                        default_decision=raw_rules["default"]["decision"],
                        default_reason=raw_rules["default"]["reason"],
                        rules=[],
                    )
                    status = 422
                    body = {"error": "COMPILATION_FAILED"}

                session = SessionState(
                    session_id=session_id,
                    night_start=cfg["night_start"],
                    night_end=cfg["night_end"],
                    hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                    gap_timeout_ms=cfg["gap_timeout_ms"],
                    accounts=accounts,
                    ruleset=compiled_rs,
                    next_seq=2,
                )
                session.history.append(
                    HistoryEvent(
                        seq=1,
                        event_type="SESSION_START",
                        ts_epoch=int(ts_dt.timestamp()),
                        ts_dt=ts_dt,
                        payload=payload,
                    )
                )
                session.processed[1] = ProcessedRecord(
                    seq=1,
                    canonical_payload=canon,
                    status=status,
                    body=body,
                    event_type="SESSION_START",
                    payload=payload,
                )
                self.sessions[session_id] = session
                return status, body
        finally:
            if not lock.locked():
                self._start_locks.pop(session_id, None)

    async def _handle_session_event(
        self,
        session: SessionState,
        seq: int,
        payload: dict[str, Any],
        canon: str,
        deadline: float,
    ) -> tuple[int, dict[str, Any]]:
        # 1. Idempotency check against already processed seq
        rec = session.processed.get(seq)
        if rec is not None:
            if rec.canonical_payload == canon:
                return rec.status, rec.body
            return 409, {"error": "PAYLOAD_MISMATCH"}

        # 2. Check against in-flight or buffered seq (concurrent duplicate!)
        existing = session.in_flight.get(seq) or session.buffer.get(seq)
        if existing is not None:
            if existing.canonical_payload != canon:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await self._await_with_deadline(existing.future, deadline)

        # 3. Stale seq check (night already moved past seq without processing it)
        if seq < session.next_seq:
            return 409, {"error": "STALE_SEQ"}

        # 4. Enqueue into session buffer and trigger single-writer pump
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        entry = BufferedEntry(
            seq=seq,
            canonical_payload=canon,
            payload=payload,
            future=fut,
            arrived_monotonic=time.monotonic(),
        )
        session.buffer[seq] = entry
        self._schedule_pump(session)
        return await self._await_with_deadline(fut, deadline)

    def _cancel_gap_timer(self, session: SessionState) -> None:
        if session.gap_timer_handle is not None:
            session.gap_timer_handle.cancel()
            session.gap_timer_handle = None
            session.gap_timer_target_seq = None

    def _ensure_gap_timer(self, session: SessionState) -> None:
        if not session.buffer:
            self._cancel_gap_timer(session)
            return
        if session.next_seq in session.buffer:
            self._cancel_gap_timer(session)
            return
        if session.gap_timer_handle is not None and session.gap_timer_target_seq == session.next_seq:
            return
        self._cancel_gap_timer(session)
        loop = asyncio.get_running_loop()
        target = session.next_seq
        delay_s = max(0.0, session.gap_timeout_ms / 1000.0)
        session.gap_timer_target_seq = target
        session.gap_timer_handle = loop.call_later(
            delay_s, self._on_gap_timeout, session, target
        )

    def _on_gap_timeout(self, session: SessionState, expected_seq: int) -> None:
        session.gap_timer_handle = None
        session.gap_timer_target_seq = None
        if session.next_seq != expected_seq or not session.buffer:
            return
        min_buffered = min(session.buffer.keys())
        if min_buffered > session.next_seq:
            telemetry.log(
                "gap_timeout_skip",
                session_id=session.session_id,
                skipped_from=session.next_seq,
                advanced_to=min_buffered,
            )
            session.next_seq = min_buffered
        self._schedule_pump(session)

    def _schedule_pump(self, session: SessionState) -> None:
        if session.pump_running:
            return
        if session.next_seq in session.buffer:
            self._cancel_gap_timer(session)
            session.pump_running = True
            asyncio.create_task(self._pump(session))
        else:
            self._ensure_gap_timer(session)

    async def _pump(self, session: SessionState) -> None:
        try:
            while session.next_seq in session.buffer:
                self._cancel_gap_timer(session)
                seq = session.next_seq
                entry = session.buffer.pop(seq)
                session.in_flight[seq] = entry

                # Snapshot mutable session state for atomic rollback on unexpected failure
                snap_accounts = copy.deepcopy(session.accounts)
                snap_holds = copy.deepcopy(session.open_holds)
                snap_fraud = set(session.confirmed_fraud_payees)
                snap_counts = dict(session.hold_counts_by_hour)
                snap_hist_len = len(session.history)
                snap_ended = session.ended
                snap_ruleset = session.ruleset

                try:
                    status, body = await self._execute_sequenced_event(session, entry)
                except Exception as exc:
                    session.accounts = snap_accounts
                    session.open_holds = snap_holds
                    session.confirmed_fraud_payees = snap_fraud
                    session.hold_counts_by_hour = snap_counts
                    del session.history[snap_hist_len:]
                    session.ended = snap_ended
                    session.ruleset = snap_ruleset
                    telemetry.log(
                        "internal_processing_error",
                        session_id=session.session_id,
                        seq=seq,
                        error=str(exc),
                    )
                    status, body = 500, {"error": "INTERNAL_ERROR"}

                session.processed[seq] = ProcessedRecord(
                    seq=seq,
                    canonical_payload=entry.canonical_payload,
                    status=status,
                    body=body,
                    event_type=entry.payload["type"],
                    payload=entry.payload,
                )
                session.in_flight.pop(seq, None)
                session.next_seq = seq + 1

                if not entry.future.done():
                    entry.future.set_result((status, body))
        finally:
            session.pump_running = False
            if session.next_seq in session.buffer:
                self._schedule_pump(session)
            else:
                self._ensure_gap_timer(session)

    async def _execute_sequenced_event(
        self,
        session: SessionState,
        entry: BufferedEntry,
    ) -> tuple[int, dict[str, Any]]:
        payload = entry.payload
        etype = payload["type"]
        ts_dt = parse_dhaka_ts(payload["ts"], "ts")

        compiled_update = None
        if etype == "RULES_UPDATE":
            elapsed = time.monotonic() - entry.arrived_monotonic
            # Zero floor: if HTTP deadline budget is exhausted, skip LLM and use deterministic fallback immediately
            budget_s = max(0.0, min(5.8, 7.0 - elapsed))
            try:
                compiled_update = await self.compiler.compile_ruleset(
                    payload["rules"], timeout_budget_s=budget_s
                )
            except CompilationFailedError as exc:
                telemetry.log(
                    "compilation_failed",
                    session_id=session.session_id,
                    seq=entry.seq,
                    detail=str(exc),
                )
                return 422, {"error": "COMPILATION_FAILED"}

        return process_event_on_session(
            session=session,
            event_payload=payload,
            ts_dt=ts_dt,
            compiled_update_ruleset=compiled_update,
        )
