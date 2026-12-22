import type { DemoSession, MoneySnapshot } from "../api/types";

const FAULT_LIFETIME_MS = 15 * 60 * 1000;
export const TIMER_WARNING_SECONDS = 180;

export type Outcome = {
  tone: "info" | "success" | "warning" | "danger";
  title: string;
  text: string;
};

export function isRunning(session: DemoSession | null) {
  return session !== null && ["EXECUTING", "RUNNING"].includes(session.state);
}

/** True while the gateway still hides the real fault. */
export function isSealed(session: DemoSession | null) {
  return session?.scenario.scenario_id.startsWith("SEALED_") ?? false;
}

/** When the simulated fault ends by itself, or null if no fault is active for this case. */
export function faultDeadline(session: DemoSession | null): number | null {
  if (!session || session.fix?.status === "APPLIED" || session.activation?.cleared_at) return null;
  if (!["FAULT_ARMED", "EXECUTING", "RUNNING", "AWAITING_REVIEW", "COMPLETED_SLOW"].includes(session.state)) {
    return null;
  }
  if (session.activation?.expires_at) return Date.parse(session.activation.expires_at);
  // A mystery case hides its fault record, but it saves when the fault was made ready.
  const armed = session.events.find((event) => event.action === "fault_armed");
  return armed ? Date.parse(armed.timestamp) + FAULT_LIFETIME_MS : null;
}

/** A case that must be finished or closed before another payment starts. */
export function isUnfinished(session: DemoSession | null) {
  return (
    session !== null &&
    (faultDeadline(session) !== null ||
      ["PREPARED", "EXECUTING", "RUNNING", "AWAITING_REVIEW", "APPROVED", "RECOVERING"].includes(session.state))
  );
}

export function money(session: DemoSession | null): MoneySnapshot | null {
  return session?.snapshots.money_after_recovery ?? session?.snapshots.money_after_execution ?? null;
}

export function moneyLabel(session: DemoSession | null) {
  const count = money(session)?.transfer_count;
  if (count === undefined || count === null) return session ? "Not checked yet" : "—";
  if (count === 0) return "Did not move";
  return count === 1 ? "Moved once" : `Moved ${count} times`;
}

export function outcome(session: DemoSession | null): Outcome {
  const proof = money(session);
  switch (session?.state) {
    case undefined:
      return { tone: "info", title: "Ready to start", text: "No payment has run yet." };
    case "PREPARED":
    case "FAULT_ARMED":
      return { tone: "warning", title: "The payment did not start", text: "Press Start new demo and try again." };
    case "EXECUTING":
    case "RUNNING":
      return { tone: "info", title: "Payment is running", text: "The result appears here when it stops." };
    case "COMPLETED":
      return { tone: "success", title: "Payment completed", text: "Money moved once and the Ledger record was saved." };
    case "COMPLETED_SLOW":
      return {
        tone: "warning",
        title: "Payment completed, but slowly",
        text: "Money moved once and the record was saved. The cause of the delay is still there.",
      };
    case "AWAITING_REVIEW":
      return {
        tone: "warning",
        title: "Stopped safely. Waiting for an engineer",
        text:
          proof?.transfer_count === 0
            ? "No money moved. Nothing is retried automatically."
            : proof?.transfer_count === 1 && proof.record_saved === false
              ? "Money moved once, but the Ledger record was not saved. Nothing is retried automatically."
              : "Nothing is retried automatically.",
      };
    case "APPROVED":
      return { tone: "warning", title: "Recovery approved", text: "The same payment has not been resumed yet." };
    case "RECOVERING":
      return { tone: "info", title: "Recovery is running", text: "The same payment is being resumed." };
    case "RECOVERED":
      return { tone: "success", title: "Payment recovered", text: "The same payment finished. Money moved once." };
    case "TIMER_ENDED":
      return {
        tone: "danger",
        title: "The fault timer ended",
        text: "The fault ended by itself, so nothing was fixed or proven. Press Start new demo.",
      };
    case "ABANDONED":
      return { tone: "info", title: "Case closed", text: "This case was closed without recovery." };
    case "EXECUTION_ERROR":
      return {
        tone: "danger",
        title: "The payment could not run",
        text: "A service did not answer before the demo could start. Check the services, then press Start new demo.",
      };
    default:
      return { tone: "info", title: "Case saved", text: "Open the investigation for details." };
  }
}
