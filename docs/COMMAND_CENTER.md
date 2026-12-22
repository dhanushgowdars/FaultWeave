# FaultWeave Command Center

## Purpose

FaultWeave is an evidence-first incident intelligence system for a banking
microservice workflow. The Command Center combines authenticated backend
operations, persisted transfer evidence, telemetry, the frozen research
classifier, evidence-backed fault localization, grounded explanations and
engineer-controlled recovery in one interface.

## Implemented service path

`Gateway → Authentication → Transaction → Payment → Account → Ledger → PostgreSQL`

The financial state is determined from persisted workflow, account and ledger
records. Model predictions never replace transaction evidence.

## Frozen classifier record

- Model: `v2-verified126-candidate-04`
- Model SHA256: `7bbf6c2b0ba57d40a45d1ac633c3b50ecfe9ed1b2ea6354d460a32fd120da0be`
- Verified dataset: 126 admitted experiments
- Split: 84 training, 21 validation, 21 test
- Feature contract: 65 observable values from an exact 60-second window
- Development evaluation: 21/21 on the small development evaluation
- Sealed unknown evaluation: 2/2 reserved runs rejected as unknown
- Deployment status: `RESEARCH_ONLY_NOT_DEPLOYED`

The 21-case and two-case results describe those exact evaluations. They are not
presented as general-world accuracy or production-readiness estimates.

## Nine trained families

1. `AUTHENTICATION_FAILURE_BURST`
2. `CONNECTION_POOL_EXHAUSTION`
3. `DATABASE_HIGH_LATENCY`
4. `DATABASE_LOCK_CONTENTION`
5. `DATABASE_UNAVAILABLE`
6. `DOWNSTREAM_ERROR_BURST`
7. `DOWNSTREAM_TIMEOUT`
8. `HIGH_LOAD`
9. `SERVICE_UNAVAILABLE`

The reserved unknown families are intermittent downstream connection failure
and latency jitter / partial degradation. They were excluded from fitting and
threshold tuning.

## Command Center pages

| Page | Connected source |
| --- | --- |
| Overview | Gateway telemetry, incident feed and saved classifier readout |
| Live demonstration | Large eight-stage topology, persisted event trace and explicit workflow actions |
| Investigation | Plain answer, complete event story, first failure, cited backend explanation and decision gate |
| Case evidence | Payment story, structured logs, database projection, citations and money proof |
| Intelligence | Frozen receipts and isolated known-fault acceptance evidence |
| Evaluation | Component propagation map, detailed fault atlas, verified dataset, trained families and unknowns |

## Evidence boundaries

- **Operational truth:** persisted transaction, account, ledger and service
  events establish workflow and funds state.
- **Fault localization:** the first saved failed step identifies where the
  workflow first recorded failure. A dependency root cause remains unconfirmed
  unless separately proven.
- **Frozen classifier:** classifies an isolated 60-second telemetry window. It does
  not identify a banking transfer or execute recovery.
- **Grounded explanation:** summarizes selected case evidence, labels inference and performs
  no financial or infrastructure action.
- **Recovery:** requires an engineer decision and resumes the same transfer and
  idempotency identity.

## Local endpoints

| Component | Address |
| --- | --- |
| Original gateway | `http://127.0.0.1:18110` |
| Isolated V2 gateway | `http://127.0.0.1:28110` |
| Candidate 04 shadow API | `http://127.0.0.1:28190` |
| Command Center preview | Printed by the installer, normally `http://127.0.0.1:61641/` |

## Acceptance interpretation

The interface reports isolated live acceptance separately for each trained
family. `PASS`, `MISMATCH` and `NOT_RUN` are retained exactly. `NOT_RUN` is
never shown as successful. A live acceptance report must reference the exact
immutable Candidate 04 receipt by SHA256 and retain observed effect, correlated
service evidence and recovery checks as separate facts.

The currently saved payment `SERVICE_UNAVAILABLE` report is a bounded isolated
lab result. It does not prove the root cause of an unrelated persisted transfer
and does not promote the run into training data.

## Component fault atlas

The Evaluation page separates the nine trained telemetry classes from related
operational failure modes. The broader modes are architecture and investigation
coverage; they are not presented as additional trained classes.

| Component | Detailed operational modes shown |
| --- | --- |
| Gateway | routing or DNS failure, gateway timeout, rate limiting, malformed requests, high load |
| Authentication | token expiry or signature failure, authorization denial, service loss, identity-store latency, failure bursts |
| Transaction | dependency timeout, error burst, service loss, invalid state transition, idempotency conflict, partial failure |
| Payment | dependency loss or timeout, ambiguous post-commit response, duplicate retry risk, error burst |
| Account | insufficient funds, atomic commit failure, post-commit timeout, row locks, database pool/latency/availability effects |
| Ledger | journal persistence failure, timeout after funds commit, service loss, duplicate journal key, reconciliation mismatch |
| PostgreSQL | high latency, pool exhaustion, lock contention, unavailability, SQL/schema mismatch, disk full/read-only state, replica lag |

## Selected-case explanation flow

Selecting a persisted case calls the gateway's existing read-only
`/api/v1/transfers/{transfer_id}/assistant/explain` contract through the local
Command Center bridge. The response must match the selected transfer, cite only
events from its evidence index, report that ground truth was not used, and keep
`safety.read_only=true`. The configured AI provider is used when available; the
gateway's cited deterministic fallback remains available when the provider is
disabled or unavailable. Neither mode performs recovery, changes balances or
writes training data.

## Safety properties

- No automatic fault activation from the browser.
- No automatic recovery.
- No model retraining or threshold changes from the Command Center.
- No ground-truth label enters the inference feature vector.
- No original PostgreSQL reset.
- Historical receipts never become current health claims.
- Stale or incomplete telemetry clears active claims.

## Local sign-in

- Username: `engineer`
- Password: `faultweave-engineer`

These credentials are for the local Command Center bridge. Do not commit new
production secrets or browser tokens to Git.

## Focused case evidence workspace (2026-10-27.6)

The Case Evidence page reads `/api/v1/command-center/cases` and explicitly orders the returned persisted transfers by their latest event timestamp, newest first. Each transfer is numbered in that presentation order.

Selecting a transfer replaces the history list with a focused detail view for that case. The view contains Payment Story, Technical Logs, Saved Database Data, Money Movement Proof, and a JSON export of the selected API record. A Back to all cases control restores the history without creating a second copy of the details.

Payment Story has one canonical ordered event rendering. All events, Successful, Failed only, Review, and Recovery filters operate on that same rendering while preserving each event's original sequence number. Review and recovery are separate because an engineer decision and a resumed or repaired workflow are different saved facts.

## Nine-family isolated live acceptance (2026-10-27.7)

`scripts.faultweave_v2_isolated_family_matrix` performs bounded research-only acceptance for the nine frozen V2 families. Every family has its admitted target, intensity and traffic profile. All observations pass through the isolated observer and 65-feature gateway contract before frozen-model inference. Runs wait for prior telemetry to age out instead of clearing or mixing the buffer.

The database-unavailable case stops and restores only the separately identified `faultweave-v2-isodb` PostgreSQL container. Every other family uses a run-scoped isolated fault lease. Each run verifies the isolated stack recovery, the original stack health, eight recovery transfers, exact 60-second receipt provenance and fault lease cleanup.

A mismatch is saved as `MISMATCH` and does not trigger training, threshold changes or retry. Safety, provenance and recovery errors stop the matrix. The final create-only matrix report records pass and mismatch counts without changing the verified dataset or frozen model.
