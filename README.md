# Night Watch — Real-Time Stateful Fraud Rule Engine (RUET CSE Fest 2K27)

Real-time banking fraud rule engine exposing `GET /health` and `POST /decide`, built for **Byte City AI Hackathon — Mission 01: Night Watch**.

## Architecture Highlights
- **Single-Worker Atomic In-Memory Engine (`uvicorn --workers 1`):** Eliminates external DB latency and lock contention across 30-request rush bursts while keeping memory under ~60 MB.
- **3-Layer Hybrid Rule Compiler:**
  - **Layer 0:** SHA-256 exact-text in-memory AST cache (0 ms, 0 API calls).
  - **Layer 1:** Deterministic recursive-descent parser built from Rule Language §1.7 + the authoritative 92-keyword registry (<1 ms, offline).
  - **Layer 2:** Batched async Google AI Studio free-tier waterfall (`gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite` -> `gemma-4-31b-it` -> `gemini-3.8-flash` -> `gemini-3.6-flash`) with per-model sliding-window RPM rate limits, 429 cooldowns, strict AST validation, and unparseable-rule rejection (`422 COMPILATION_FAILED`).
- **Per-Session OOO Sequencer:** Single-writer async pump per `session_id` with anchored 1500 ms gap timeout (`409 STALE_SEQ` on late arrivals), strict canonical JSON idempotency (`409 PAYLOAD_MISMATCH`), and `received_at`-agnostic duplicate replay.
- **Complete Feature & Ledger Engine:** All 8 built-in facts, all 49 historical `f.*` features (respecting the 6 include-current vs. 43 exclude-current semantics), Dhaka-clock (`+06:00`) hold capacity, irreversible freezes, `INTERNAL` transfers, and `ANALYST_VERDICT` settlement + permanent `counterparty.confirmed_fraud`.

## API Endpoints
- `GET /health` -> `200 {"status": "ok"}`
- `POST /decide` -> Evaluates `SESSION_START`, `RULES_UPDATE`, `SESSION_END`, `ANALYST_VERDICT`, and all 11 banking/security event types, returning `200`, `400` (stateless validation), `409` (`STALE_SEQ` / `PAYLOAD_MISMATCH`), or `422` (`COMPILATION_FAILED`).

## Quick Start (Local)
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Run Full Test Suite
```bash
pytest -q
```
