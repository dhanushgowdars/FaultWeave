import { describe, expect, it } from "vitest";

import type { DemoSession, TransferEvidence } from "../api/types";
import { faultDeadline, isUnfinished, moneyLabel, outcome } from "./demoCase";
import { buildJourney, runningMessage, stagesAfter } from "./journey";

type Observed = NonNullable<NonNullable<DemoSession["diagnosis"]>["observed"]>;
const at = (second: number) => new Date(Date.UTC(2026, 11, 22, 12, 0, second)).toISOString();

const START = ["transaction transfer_received SUCCEEDED", "transaction payment_execution STARTED"];
const TO_ACCOUNT = [...START, "payment payment_received SUCCEEDED", "payment account_commit STARTED"];
const TO_LEDGER = [...TO_ACCOUNT, "payment account_commit SUCCEEDED", "payment ledger_posting STARTED"];
const FAILED_END = "transaction payment_execution FAILED";
const NORMAL = [...TO_LEDGER, "payment ledger_posting SUCCEEDED", "payment payment_completed SUCCEEDED", "transaction transfer_completed SUCCEEDED"];

function evidenceOf(steps: string[]) {
  return {
    timeline: steps.map((text, index) => {
      const [service, step, status] = text.split(" ");
      return { event_id: `e${index}`, sequence: index, attempt: 1, timestamp: at(index + 2), service, step, status, detail: "saved text", request_id: "r", trace_id: "t", run_id: "x" };
    }),
  } as unknown as TransferEvidence;
}

function caseOf(state: string, cause: string, observed: Observed, saved: boolean, transfers = 1, mode = "CONTROLLED") {
  return {
    session_id: "demo-1", state, mode,
    scenario: { scenario_id: mode === "MYSTERY" ? "SEALED_MYSTERY_FAULT" : "any" },
    transfer: { amount_minor: 100000, currency: "INR" },
    diagnosis: { cause, title: "A cause", service: observed.affected_service, confidence: "HIGH", evidence: [], missing_evidence: [], other_possible_causes: [], observed },
    snapshots: { money_after_execution: { transfer_count: transfers, ledger_record_count: saved ? 1 : 0, record_saved: saved } },
    events: [
      { sequence: 1, timestamp: at(0), action: "session_prepared", status: "READY", detail: "" },
      { sequence: 2, timestamp: at(1), action: "fault_armed", status: "READY", detail: "" },
      { sequence: 3, timestamp: at(40), action: "transfer_executed", status: state === "AWAITING_REVIEW" ? "REQUIRES_REVIEW" : "SUCCEEDED", detail: "" },
    ],
  } as unknown as DemoSession;
}

const finalStages = (session: DemoSession, steps: string[]) => stagesAfter(buildJourney(session, evidenceOf(steps)), session);
const timeout = { calling_service: "payment", status_code: null, error_type: "ReadTimeout", response_ms: 6003 };

describe("the 8 stages", () => {
  it("shows Account and Ledger as worked in a normal payment", () => {
    const stages = finalStages(caseOf("COMPLETED", "NO_PROBLEM", { affected_service: "ledger", status_code: null, error_type: null, response_ms: 40 }, true), NORMAL);
    expect(Object.values(stages).map((stage) => stage.state)).toEqual(Array(8).fill("success"));
  });

  it.each([
    [503, "Not available"],
    [500, "Error"],
  ])("marks Ledger as failed after code %s", (status_code, tag) => {
    const stages = finalStages(caseOf("AWAITING_REVIEW", "X", { affected_service: "ledger", calling_service: "payment", status_code, error_type: "HTTPStatusError", response_ms: 15 }, false), [...TO_LEDGER, "payment ledger_posting FAILED", FAILED_END]);
    expect(stages.ledger).toMatchObject({ state: "danger", tag });
    expect(stages.account).toMatchObject({ state: "success", text: "Money moved once" });
    expect(stages.transaction.state).toBe("warning");
    expect(stages.payment.state).toBe("success");
    expect(stages.database.text).toBe("Money moved, record not saved");
  });

  it("says No reply after a timeout and never says the service is down", () => {
    const session = caseOf("AWAITING_REVIEW", "NO_REPLY", { ...timeout, affected_service: "account" }, false, 0);
    const steps = [...TO_ACCOUNT, "payment account_commit FAILED", FAILED_END];
    const stages = finalStages(session, steps);
    expect(stages.account).toEqual({ state: "danger", tag: "No reply", text: "No answer after 6.0 s" });
    expect(stages.ledger.tag).toBe("Not reached");
    expect(JSON.stringify([stages, buildJourney(session, evidenceOf(steps))])).not.toMatch(/\bdown\b|unavailable|not available/i);
  });

  it("marks Payment as the failed stage although Transaction saved the event", () => {
    const session = caseOf("AWAITING_REVIEW", "SERVICE_DOWN", { affected_service: "payment", calling_service: "transaction", status_code: 503, error_type: "HTTPStatusError", response_ms: 12 }, false, 0);
    const stages = finalStages(session, [...START, FAILED_END]);
    expect(stages.payment).toMatchObject({ state: "danger", tag: "Not available" });
    expect(stages.transaction.state).toBe("warning");
    expect([stages.account.tag, stages.ledger.tag]).toEqual(["Not reached", "Not reached"]);
  });

  it("shows a slow Ledger as worked, but slow", () => {
    const stages = finalStages(caseOf("COMPLETED_SLOW", "SLOW_DATABASE", { affected_service: "ledger", status_code: null, error_type: null, response_ms: 1568 }, true), NORMAL);
    expect(stages.ledger).toEqual({ state: "success", tag: "Done, but slow", text: "Record saved after 1.6 s" });
  });

  it("replays one event at a time, with Ledger active while it works", () => {
    const session = caseOf("COMPLETED", "NO_PROBLEM", { affected_service: "ledger" }, true);
    const journey = buildJourney(session, evidenceOf(NORMAL));
    expect(stagesAfter(journey.slice(0, 8), session).ledger.state).toBe("active");
    expect(stagesAfter([], session).customer.state).toBe("idle");
  });
});

describe("the running message", () => {
  it("names the service that the payment is really waiting for", () => {
    const session = caseOf("EXECUTING", "X", {}, false);
    expect(runningMessage(session, evidenceOf(TO_LEDGER))).toBe("Payment is waiting for Ledger");
    expect(runningMessage(session, evidenceOf(TO_ACCOUNT))).toBe("Payment is waiting for Account");
    expect(runningMessage(session, evidenceOf(START))).toBe("Transaction is waiting for Payment");
    expect(runningMessage(session, null)).toBe("Payment is running");
  });

  it("gives no hint for a mystery fault", () => {
    expect(runningMessage(caseOf("RUNNING", "X", {}, false, 1, "MYSTERY"), evidenceOf(TO_LEDGER))).toBe("Payment is running");
  });
});

describe("the current case", () => {
  it("uses the fault record for the timer, and the saved event for a mystery fault", () => {
    const open = caseOf("AWAITING_REVIEW", "X", {}, false);
    expect(faultDeadline({ ...open, activation: { armed_at: at(1), expires_at: at(50), cleared_at: null } })).toBe(Date.parse(at(50)));
    expect(faultDeadline(caseOf("AWAITING_REVIEW", "X", {}, false, 1, "MYSTERY"))).toBe(Date.parse(at(1)) + 900_000);
    expect(faultDeadline({ ...open, fix: { status: "APPLIED" } })).toBeNull();
    expect(faultDeadline({ ...open, state: "TIMER_ENDED" })).toBeNull();
    expect(isUnfinished(open)).toBe(true);
    expect(isUnfinished({ ...open, state: "TIMER_ENDED" })).toBe(false);
  });

  it("reports the money that was counted, never a guess", () => {
    expect(moneyLabel(caseOf("AWAITING_REVIEW", "X", {}, false, 0))).toBe("Did not move");
    expect(moneyLabel(caseOf("AWAITING_REVIEW", "X", {}, false, 1))).toBe("Moved once");
    expect(moneyLabel({ ...caseOf("AWAITING_REVIEW", "X", {}, false), snapshots: {} })).toBe("Not checked yet");
    expect(outcome(caseOf("AWAITING_REVIEW", "X", {}, false, 1)).text).toMatch(/record was not saved/);
    expect(outcome(caseOf("TIMER_ENDED", "X", {}, false)).text).toMatch(/nothing was fixed/);
  });
});
