import type { DemoEvent, DemoSession, TransferEvidence, TransferTimelineEvent } from "../api/types";
import { formatMoney, serviceLabel } from "./presentation";

export type StageKey =
  | "customer" | "gateway" | "authentication" | "transaction"
  | "payment" | "account" | "ledger" | "database";
export type StageState = "idle" | "active" | "success" | "danger" | "warning";
export type Stage = { state: StageState; tag: string; text: string };
export type Stages = Record<StageKey, Stage>;

export type JourneyEvent = {
  key: string;
  time: string;
  service: string;
  title: string;
  what: string;
  why: string;
  result: string;
  tone: "neutral" | "success" | "warning" | "danger" | "info";
  action: string;
  status: string;
  rawText: string;
  eventId: string | null;
  requestId: string | null;
  traceId: string | null;
};

type Failure = { tag: string; short: string; sentence: string };

export function seconds(milliseconds: number) {
  return milliseconds < 1000 ? `${Math.round(milliseconds)} ms` : `${(milliseconds / 1000).toFixed(1)} s`;
}

/** Say only what was observed. No answer is "No reply"; it does not prove the service is down. */
export function describeFailure(session: DemoSession, service: string): Failure {
  const name = serviceLabel(service);
  const seen = session.diagnosis?.observed;
  if (!seen || seen.affected_service !== service) {
    return { tag: "Failed", short: "This step failed", sentence: `The ${name} step failed.` };
  }
  const caller = serviceLabel(seen.calling_service ?? undefined);
  const time = seen.response_ms == null ? null : seconds(seen.response_ms);
  if (seen.status_code == null) {
    if (/timeout/i.test(seen.error_type ?? "")) {
      return {
        tag: "No reply",
        short: time ? `No answer after ${time}` : "No answer",
        sentence: `${caller} got no reply from ${name}${time ? ` and stopped waiting after ${time}` : ""}.`,
      };
    }
    return {
      tag: "No connection",
      short: "Could not be reached",
      sentence: `${caller} could not connect to ${name}.`,
    };
  }
  const after = time ? ` after ${time}` : "";
  return seen.status_code === 503
    ? {
        tag: "Not available",
        short: `Answered "not available"${after}`,
        sentence: `${name} answered ${caller} with "not available" (code 503)${after}.`,
      }
    : {
        tag: "Error",
        short: `Answered with an error${after}`,
        sentence: `${name} answered ${caller} with an error (code ${seen.status_code})${after}.`,
      };
}

type Words = Pick<JourneyEvent, "title" | "what" | "why" | "result" | "tone">;

function sessionWords(event: DemoEvent, session: DemoSession): Words {
  const failed = event.status === "REQUIRES_REVIEW";
  const words: Record<string, Words> = {
    session_prepared: {
      title: "Case saved", what: "The payment details were saved as a new case.",
      why: "Every later event belongs to this one case.", result: "Saved", tone: "success",
    },
    fault_armed: {
      title: session.mode === "MYSTERY" ? "Hidden fault made ready" : "Simulated fault made ready",
      what: "The fault affects only this demo payment.",
      why: "Other payments are not touched. The fault stays until it is fixed or its timer ends.",
      result: "Ready", tone: "info",
    },
    transfer_executed: failed
      ? {
          title: "Payment paused", what: "The payment stopped and is waiting for an engineer.",
          why: "Nothing is retried automatically, so the customer cannot be charged twice.",
          result: "Waiting", tone: "warning",
        }
      : {
          title: "Payment finished", what: "The payment reached its end.",
          why: "The balances and the Ledger record were read back and checked.", result: "Done", tone: "success",
        },
    payment_diagnosed: {
      title: "Evidence checked",
      what: session.diagnosis
        ? `${session.diagnosis.cause === "NO_PROBLEM" ? "Result" : "Likely cause"}: ${session.diagnosis.title}.`
        : event.detail,
      why: "This comes from response codes, times, service logs and database activity.",
      result: "Checked", tone: "info",
    },
    fix_applied: {
      title: "Fix applied", what: "The fix was applied. It is not proven yet.",
      why: "Only a real test payment can show that the service works again.", result: "Not proven", tone: "warning",
    },
    health_checked: {
      title: "Health check", what: event.detail,
      why: "Recovery stays blocked until this check passes.",
      result: event.status === "PASSED" ? "Passed" : "Failed", tone: event.status === "PASSED" ? "success" : "danger",
    },
    recovery_approved: {
      title: "Recovery approved", what: "An engineer approved resuming the same payment.",
      why: "A person decides. The system never recovers by itself.", result: "Approved", tone: "info",
    },
    recovery_verified: {
      title: "Recovery proven", what: event.detail,
      why: "The balances and the Ledger record were checked again.", result: "Proven", tone: "success",
    },
    case_analyzed: {
      title: "Written explanation saved", what: "A read-only explanation of this case was saved.",
      why: "It only describes the evidence. It cannot change money.", result: "Saved", tone: "info",
    },
    challenge_revealed: {
      title: "Real cause revealed", what: "The hidden fault was shown after the diagnosis was saved.",
      why: "The diagnosis could not be changed to match the answer.", result: "Revealed", tone: "info",
    },
  };
  return (
    words[event.action] ?? {
      title: event.action.replaceAll("_", " "), what: event.detail, why: "It is part of the saved case history.",
      result: event.status.replaceAll("_", " ").toLowerCase(), tone: "neutral",
    }
  );
}

function transferWords(event: TransferTimelineEvent, session: DemoSession, paymentFailed: boolean): Words {
  const started = event.status === "STARTED";
  const failed = event.status === "FAILED";
  const base = { result: failed ? "Failed" : started ? "Started" : "Done", tone: failed ? "danger" : started ? "info" : "success" } as const;
  const failure = (service: string) => describeFailure(session, service);
  switch (event.step) {
    case "transfer_received":
      return { ...base, title: "Payment created", what: "The login was accepted and the payment was saved.", why: "It now has one fixed ID, so a retry cannot create a second payment." };
    case "payment_execution":
      if (started) return { ...base, title: "Payment asked to continue", what: "Transaction asked Payment to handle the money.", why: "Transaction now waits for Payment's answer." };
      return paymentFailed
        ? { ...base, title: "Payment step failed", what: failure("payment").sentence, why: "Without a clear answer, the payment is paused and not repeated.", result: failure("payment").tag }
        : { ...base, title: "Payment paused for review", what: "Transaction stopped because a later step failed.", why: "The payment waits for an engineer.", result: "Waiting", tone: "warning" };
    case "payment_received":
      return { ...base, title: "Payment received the request", what: "Payment saved the request.", why: "Payment now asks Account to move the money." };
    case "account_commit":
      if (started) return { ...base, title: "Account asked to move money", what: "Payment asked Account to take the money from the sender and give it to the recipient.", why: "Both changes happen together or not at all." };
      return failed
        ? { ...base, title: "Money step failed", what: failure("account").sentence, why: "The payment is paused so the balances can be checked first.", result: failure("account").tag }
        : { ...base, title: "Money moved", what: "Account moved the money from the sender to the recipient.", why: "It happened once. A retry uses the same ID and cannot move it again." };
    case "ledger_posting":
      if (started) return { ...base, title: "Ledger asked to save the record", what: "Payment asked Ledger to save the permanent record.", why: "The bank needs this record to prove what happened." };
      return failed
        ? { ...base, title: "Record step failed", what: failure("ledger").sentence, why: "The money already moved, so repeating the payment would be wrong.", result: failure("ledger").tag }
        : { ...base, title: "Record saved", what: "Ledger saved the permanent record.", why: "The money movement now has matching proof." };
    case "payment_completed":
      return { ...base, title: "Payment confirmed", what: "Payment confirmed the money and the record.", why: "Both parts are done." };
    case "transfer_completed":
      return { ...base, title: "Payment completed", what: "Transaction marked the payment as completed.", why: "The customer can be told that it worked." };
    case "engineer_review":
    case "review":
      return { ...base, title: "Engineer review saved", what: "The engineer's approval was saved with the payment.", why: "The same payment may now continue.", result: "Reviewed", tone: "info" };
    default:
      return { ...base, title: event.step.replaceAll("_", " "), what: event.detail, why: "It is part of the saved payment history." };
  }
}

/** Tracks whether Payment itself failed, or only passed on a later failure. */
function paymentIsTheFailure() {
  let laterStepFailed = false;
  return (event: { action: string; status: string }) => {
    if (event.action === "payment_execution" && event.status === "STARTED") laterStepFailed = false;
    if (["account_commit", "ledger_posting"].includes(event.action) && event.status === "FAILED") laterStepFailed = true;
    return event.action === "payment_execution" && event.status === "FAILED" && !laterStepFailed;
  };
}

/** All saved events of one case, in the order they really happened. */
export function buildJourney(session: DemoSession | null, evidence: TransferEvidence | null): JourneyEvent[] {
  if (!session) return [];
  const paymentFailed = paymentIsTheFailure();
  const fromSession = session.events.map((event): JourneyEvent => ({
    key: `case-${event.sequence}`, time: event.timestamp, service: "Demo control",
    ...sessionWords(event, session),
    action: event.action, status: event.status, rawText: event.detail, eventId: null, requestId: null, traceId: null,
  }));
  const fromTransfer = (evidence?.timeline ?? []).map((event): JourneyEvent => ({
    key: event.event_id, time: event.timestamp, service: serviceLabel(event.service),
    ...transferWords(event, session, paymentFailed({ action: event.step, status: event.status })),
    action: event.step, status: event.status, rawText: event.detail,
    eventId: event.event_id, requestId: event.request_id, traceId: event.trace_id,
  }));
  return [...fromSession, ...fromTransfer].sort((left, right) => Date.parse(left.time) - Date.parse(right.time));
}

const WAITING_TEXT: Record<StageKey, string> = {
  customer: "waiting for a payment",
  gateway: "waiting for the request",
  authentication: "waiting to check the login",
  transaction: "waiting to create the payment",
  payment: "waiting to handle the payment",
  account: "waiting to move money",
  ledger: "waiting to save the record",
  database: "waiting for the final proof",
};

/** The state of the 8 stages after the given saved events. */
export function stagesAfter(events: JourneyEvent[], session: DemoSession | null): Stages {
  const stages = Object.fromEntries(
    Object.entries(WAITING_TEXT).map(([key, text]) => [key, { state: "idle", tag: "Waiting", text }]),
  ) as Stages;
  if (!session) return stages;
  const set = (key: StageKey, state: StageState, tag: string, text: string) => {
    stages[key] = { state, tag, text };
  };
  const fail = (key: "payment" | "account" | "ledger") => {
    const failure = describeFailure(session, key);
    set(key, "danger", failure.tag, failure.short);
  };
  const notReached = () => {
    for (const key of ["payment", "account", "ledger"] as const) {
      if (stages[key].state === "idle") set(key, "idle", "Not reached", "The payment stopped before this step");
    }
  };
  const paymentFailed = paymentIsTheFailure();

  for (const event of events) {
    const isPaymentFailure = paymentFailed(event);
    const step = `${event.action}:${event.status}`;
    switch (event.action) {
      case "session_prepared":
        set("customer", "success", "Done", `${formatMoney(session.transfer.amount_minor, session.transfer.currency)} to ${session.presentation?.recipient_name ?? "the recipient"}`);
        set("gateway", "success", "Done", "Accepted and saved the case");
        break;
      case "transfer_received":
        set("authentication", "success", "Done", "Login accepted");
        set("transaction", "active", "Working", "Created the payment");
        break;
      case "payment_received":
        set("payment", "active", "Working", "Received the payment");
        break;
      case "payment_completed":
        set("payment", "success", "Done", "Confirmed money and record");
        break;
      case "transfer_completed":
        set("transaction", "success", "Done", "Payment completed");
        break;
      case "engineer_review":
        set("transaction", "active", "Approved", "Resuming the same payment");
        break;
      case "transfer_executed":
      case "recovery_verified": {
        const proof = event.action === "recovery_verified" ? session.snapshots.money_after_recovery : session.snapshots.money_after_execution;
        if (event.status === "REQUIRES_REVIEW") notReached();
        if (proof?.record_saved) set("database", "success", "Proven", "Money and record are saved");
        else if (proof) set("database", "warning", "Not complete", proof.transfer_count ? "Money moved, record not saved" : "No money moved, no record");
        else set("database", "idle", "Not checked", "No proof was read");
        break;
      }
    }
    switch (step) {
      case "payment_execution:STARTED":
        set("transaction", "success", "Done", "Created the payment");
        set("payment", "active", "Working", "Asked to handle the payment");
        break;
      case "payment_execution:FAILED":
        if (isPaymentFailure) fail("payment");
        set("transaction", "warning", "Waiting", "Paused for an engineer");
        notReached();
        break;
      case "account_commit:STARTED":
        set("payment", "success", "Done", "Handling the payment");
        set("account", "active", "Working", "Moving the money");
        break;
      case "account_commit:SUCCEEDED":
        set("account", "success", "Done", "Money moved once");
        break;
      case "account_commit:FAILED":
        fail("account");
        break;
      case "ledger_posting:STARTED":
        set("ledger", "active", "Working", "Saving the record");
        break;
      case "ledger_posting:SUCCEEDED": {
        const seen = session.diagnosis?.observed;
        const slow = session.diagnosis?.cause === "SLOW_DATABASE" && seen?.affected_service === "ledger" && session.state !== "RECOVERED";
        set("ledger", "success", slow ? "Done, but slow" : "Done", slow && seen?.response_ms ? `Record saved after ${seconds(seen.response_ms)}` : "Record saved");
        break;
      }
      case "ledger_posting:FAILED":
        fail("ledger");
        break;
    }
  }
  return stages;
}

/** What to say while the real payment is still running. A mystery case never gets a hint. */
export function runningMessage(session: DemoSession | null, evidence: TransferEvidence | null) {
  if (!session || session.mode !== "CONTROLLED" || !evidence?.timeline.length) return "Payment is running";
  const last = evidence.timeline[evidence.timeline.length - 1];
  if (last.status === "STARTED") {
    const waitingFor = { payment_execution: "Payment", account_commit: "Account", ledger_posting: "Ledger" }[last.step];
    if (waitingFor) return `${waitingFor === "Payment" ? "Transaction" : "Payment"} is waiting for ${waitingFor}`;
  }
  if (last.step === "transfer_completed") return "Payment finished. Collecting the evidence";
  if (last.step === "payment_execution" && last.status === "FAILED") {
    return "Payment stopped. Collecting the evidence";
  }
  return "Payment is running";
}
