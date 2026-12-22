# FaultWeave verified project status

## Completed

- Banking microservice workflow with Gateway, Authentication, Transaction,
  Payment, Account, Ledger and PostgreSQL.
- Structured logging and correlated request, trace, transfer and evidence IDs.
- Controlled fault mechanisms for nine known fault families.
- Verified V2 dataset with 126 admitted experiments and 65 observable features.
- Frozen Candidate 04 model and exact artifact identity checks.
- Two sealed unknown evaluations retained outside model fitting and tuning.
- Frozen-model FastAPI shadow service.
- One-shot, rolling and passive live telemetry pilots.
- Authenticated Command Center bridge and persisted case reader.
- Evidence-backed first-failure localization and saved grounded explanations.
- Explicit engineer workflow for preparation, execution, analysis, approval and
  same-transfer recovery.
- Unified frontend using real backend data without the old hard-coded sample UI.
- Nine-family live acceptance matrix that distinguishes PASS, MISMATCH and NOT RUN.

## Measured scope

The verified dataset covers all nine trained families. Isolated live acceptance
coverage is reported independently and may be smaller. Development and sealed
unknown results retain their exact sample counts and are not general accuracy
claims.

## Protected artifacts

The Command Center integration does not retrain Candidate 04, rewrite the
verified dataset, reset PostgreSQL, automatically activate faults, change
Docker resources or deploy the project.

## Command Center case workspace update (2026-10-27.6)

- Persisted cases are shown as a numbered newest-to-oldest list.
- A selected case opens in a separate complete evidence workspace.
- The duplicate Payment Story table was removed; each persisted event is shown once.
- Payment Story filters are All events, Successful, Failed only, Review, and Recovery.
- Technical logs, database projection, journal proof, grounded explanation, and JSON export remain connected to the selected real case.
- This UI update performs no training, fault injection, dataset write, PostgreSQL reset, or deployment.

## Nine-family live acceptance runner (2026-10-27.7)

- Family-specific isolated acceptance is available for all nine trained V2 classes.
- The runner starts no public service and writes only create-once runtime evidence.
- Frozen-model mismatches remain visible and never trigger retraining.
- The original gateway and original PostgreSQL are read-only validation subjects.
- Database unavailability is confined to the separately identified isolated PostgreSQL container.
- Successful reports feed the existing Evaluation acceptance matrix through receipt SHA256 verification.
