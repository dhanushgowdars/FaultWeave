import { CircleHelp } from "lucide-react";

import type { DemoScenario } from "../api/types";
import { groupScenarios, MYSTERY, scenarioText, scenarioTitle } from "../lib/scenarios";

export function ScenarioPicker({ scenarios, value, disabled, onChange }: { scenarios: DemoScenario[]; value: string; disabled: boolean; onChange: (value: string) => void }) {
  const chosen = scenarios.find((item) => item.scenario_id === value);
  return (
    <>
      <fieldset className="scenario-groups" disabled={disabled}>
        <legend className="sr-only">Scenario</legend>
        {groupScenarios(scenarios).map((group) => (
          <div className={`scenario-group group-${group.service}`} key={group.service}>
            <h3>{group.label}</h3>
            {group.items.map((scenario) => (
              <label key={scenario.scenario_id} className={scenario.scenario_id === value ? "scenario chosen" : "scenario"}>
                <input type="radio" name="scenario" value={scenario.scenario_id} checked={scenario.scenario_id === value} onChange={() => onChange(scenario.scenario_id)} />
                {scenarioTitle(scenario)}
              </label>
            ))}
          </div>
        ))}
        <button type="button" className={value === MYSTERY ? "mystery chosen" : "mystery"} aria-pressed={value === MYSTERY} onClick={() => onChange(MYSTERY)}>
          <CircleHelp size={20} /><span><strong>Mystery fault</strong><small>The server hides 1 of 9 faults</small></span>
        </button>
      </fieldset>
      <p className="scenario-text">
        {value === MYSTERY
          ? "Nobody in the room knows the fault. FaultWeave must find it from evidence before the answer is shown."
          : chosen ? scenarioText(chosen) : "Choose what should happen to this payment."}
      </p>
    </>
  );
}
