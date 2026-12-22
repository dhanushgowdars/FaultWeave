import { ArrowDown, ArrowLeft, ArrowRight } from "lucide-react";

import type { StageKey, Stages } from "../lib/journey";

const TOP: Array<[StageKey, string]> = [["customer", "Customer payment"], ["gateway", "API Gateway"], ["authentication", "Authentication"], ["transaction", "Transaction"]];
// The second row is read from right to left.
const BOTTOM: Array<[StageKey, string]> = [["database", "PostgreSQL proof"], ["ledger", "Ledger"], ["account", "Account"], ["payment", "Payment"]];

export function StageDiagram({ stages }: { stages: Stages }) {
  const card = ([key, name]: [StageKey, string], number: number) => {
    const stage = stages[key];
    return (
      <div className={`stage stage-${stage.state}`} data-testid={`stage-${key}`} data-state={stage.state}>
        <span className="stage-number">Stage {number}</span>
        <strong><i />{name}</strong>
        <span className="stage-text">{stage.text}</span>
        <b className="stage-tag">{stage.tag}</b>
      </div>
    );
  };
  return (
    <div className="diagram">
      <div className="diagram-key">
        <span><i className="dot active" />Active</span><span><i className="dot success" />Worked</span>
        <span><i className="dot danger" />Failed</span><span><i className="dot warning" />Waiting for the engineer</span>
      </div>
      <div className="stage-row">
        {TOP.map((item, index) => (
          <div className="stage-slot" key={item[0]}>
            {card(item, index + 1)}
            {index < 3 && <ArrowRight className={`arrow arrow-${stages[TOP[index + 1][0]].state}`} aria-hidden />}
          </div>
        ))}
      </div>
      <div className="stage-turn"><ArrowDown className={`arrow-${stages.payment.state}`} aria-hidden /></div>
      <div className="stage-row">
        {BOTTOM.map((item, index) => (
          <div className="stage-slot" key={item[0]}>
            {card(item, 8 - index)}
            {index < 3 && <ArrowLeft className={`arrow arrow-${stages[item[0]].state}`} aria-hidden />}
          </div>
        ))}
      </div>
    </div>
  );
}
