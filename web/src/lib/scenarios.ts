import type { DemoScenario } from "../api/types";

export const MYSTERY = "MYSTERY";

const WORDS: Record<string, [string, string]> = {
  "normal-transfer": ["Normal payment", "Everything works. Money moves once and the record is saved."],
  "payment-service-unavailable": ["Payment service unavailable", "Payment refuses the request. No money moves."],
  "account-response-timeout": ["Account does not reply", "Payment waits for Account and gets no answer."],
  "account-error-response": ["Account internal error", "Account answers with an error before money moves."],
  "ledger-service-unavailable": ["Ledger unavailable", "Money moves once, then Ledger refuses to save the record."],
  "ledger-response-timeout": ["Ledger does not reply", "Money moves once, then Ledger gives no answer."],
  "ledger-error-response": ["Ledger internal error", "Money moves once, then Ledger answers with an error."],
  "ledger-slow-database": ["Ledger database is slow", "The payment completes, but saving the record is slow."],
  "ledger-database-lock": ["Ledger database lock", "Ledger waits for a locked record. This takes about 15 seconds."],
  "ledger-no-free-connections": ["Ledger has no free connections", "Ledger cannot get a database connection. About 5 seconds."],
};

export function scenarioTitle(scenario: DemoScenario) {
  return WORDS[scenario.scenario_id]?.[0] ?? scenario.title;
}

export function scenarioText(scenario: DemoScenario) {
  return WORDS[scenario.scenario_id]?.[1] ?? scenario.summary;
}

/** Group by the service that the scenario affects, as reported by the gateway. */
export function groupScenarios(scenarios: DemoScenario[]) {
  const groups: Record<string, DemoScenario[]> = {};
  for (const scenario of scenarios) {
    const service = scenario.target?.split("->").pop() ?? "normal";
    (groups[service] ??= []).push(scenario);
  }
  const order = ["normal", "payment", "account", "ledger"];
  return Object.entries(groups)
    .sort(([left], [right]) => (order.indexOf(left) + 10) % 10 - (order.indexOf(right) + 10) % 10)
    .map(([service, items]) => ({
      service,
      label: service === "normal" ? "No fault" : service.charAt(0).toUpperCase() + service.slice(1),
      items,
    }));
}
