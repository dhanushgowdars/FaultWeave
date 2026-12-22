import { AlertTriangle, ArrowRight, LoaderCircle, Play, RotateCcw, SkipForward } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { DemoScenario, DemoSession, PaymentFormValue, Readiness, TransferEvidence } from "../api/types";
import { JourneyTimeline } from "../components/JourneyTimeline";
import { PaymentForm } from "../components/PaymentForm";
import { ScenarioPicker } from "../components/ScenarioPicker";
import { StageDiagram } from "../components/StageDiagram";
import { Badge } from "../components/ui";
import { isSealed, isUnfinished, moneyLabel, outcome } from "../lib/demoCase";
import { buildJourney, describeFailure, runningMessage, stagesAfter } from "../lib/journey";
import { FIRST_DETAILS, SENDER_ACCOUNT, type PaymentDetails } from "../lib/paymentDetails";
import { formatTime, serviceLabel } from "../lib/presentation";
import { MYSTERY } from "../lib/scenarios";

export type RunPhase = "idle" | "checking" | "preparing" | "running";
export type ReadinessState = { status: "checking" | "ready" | "blocked" | "unreachable"; value: Readiness | null; message: string | null };

const BRIDGE_COMMAND = ".venv\\Scripts\\python.exe scripts/live_telemetry_bridge.py";

function ReadinessNotice({ readiness, onCheck, onStartNew }: { readiness: ReadinessState; onCheck: () => void; onStartNew: () => void }) {
  if (readiness.status === "ready") return null;
  if (readiness.status === "checking") {
    return <div className="notice notice-info" role="status"><LoaderCircle className="spin" size={18} /><div><strong>Checking that the demo is ready…</strong></div></div>;
  }
  const value = readiness.value;
  return (
    <div className="notice notice-danger" role="alert" data-testid="not-ready">
      <AlertTriangle size={20} />
      <div>
        <strong>The demo cannot start yet</strong>
        {readiness.status === "unreachable" && <p>{readiness.message}</p>}
        {value && value.telemetry_bridge.status !== "RUNNING" && <p>The telemetry bridge is not running, so the diagnosis cannot read the service logs. Open a terminal in the project folder and run: <code>{BRIDGE_COMMAND}</code></p>}
        {value && value.database_check !== "WORKING" && <p>The database activity check is not working. Check that the PostgreSQL container is running in Docker Desktop.</p>}
        {value?.fault_active && <p>A fault from an earlier demo is still active. Press "Start new demo" to clear it.</p>}
      </div>
      <div className="notice-actions">
        {value?.fault_active && <button className="button primary compact" onClick={onStartNew}>Start new demo</button>}
        <button className="button secondary compact" onClick={onCheck}>Check again</button>
      </div>
    </div>
  );
}

export function DemoPage({
  scenarios, session, evidence, phase, runStartedAt, replay, readiness, onRun, onReplay, onCheck, onStartNew, onInvestigate,
}: {
  scenarios: DemoScenario[];
  session: DemoSession | null;
  evidence: TransferEvidence | null;
  phase: RunPhase;
  runStartedAt: number | null;
  /** Number of events shown so far, or null when all are shown. */
  replay: number | null;
  readiness: ReadinessState;
  onRun: (value: PaymentFormValue) => void;
  onReplay: (value: number | null) => void;
  onCheck: () => void;
  onStartNew: () => void;
  onInvestigate: () => void;
}) {
  const [details, setDetails] = useState<PaymentDetails>(FIRST_DETAILS);
  const [scenarioId, setScenarioId] = useState("ledger-service-unavailable");
  const [now, setNow] = useState(() => Date.now());
  const diagram = useRef<HTMLElement>(null);

  const running = phase !== "idle";
  const live = phase === "running";
  const unfinished = isUnfinished(session) && !running;
  const journey = useMemo(() => buildJourney(session, evidence), [session, evidence]);
  const visible = live ? journey : replay === null ? journey : journey.slice(0, replay);
  const stages = useMemo(() => stagesAfter(visible, session), [visible, session]);
  const current = replay !== null && !live ? visible[visible.length - 1] : null;
  const finished = !running && replay === null;
  const result = outcome(session);
  const seconds = runStartedAt === null ? 0 : Math.max(0, Math.floor((now - runStartedAt) / 1000));

  useEffect(() => {
    if (!live) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    diagram.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    return () => window.clearInterval(timer);
  }, [live]);

  function submit(event: React.FormEvent) {
    event.preventDefault();
    onRun({
      mode: scenarioId === MYSTERY ? "MYSTERY" : "CONTROLLED",
      ...(scenarioId === MYSTERY ? {} : { scenario_id: scenarioId }),
      source_account_number: SENDER_ACCOUNT,
      amount_minor: Math.round(Number(details.amount) * 100),
      currency: "INR",
      sender_name: details.sender_name.trim(),
      recipient_name: details.recipient_name.trim(),
      payment_channel: details.channel,
      purpose: details.purpose.trim(),
    });
  }

  const failedService = session?.diagnosis?.cause !== "NO_PROBLEM" && ["AWAITING_REVIEW", "APPROVED", "RECOVERED", "TIMER_ENDED", "ABANDONED"].includes(session?.state ?? "")
    ? session?.diagnosis?.observed?.affected_service ?? null
    : null;
  const facts: Array<[string, string]> = [
    ["Payment", !session ? "Not started" : finished ? result.title : running ? "Running" : "Replay in progress"],
    ["Money", finished ? moneyLabel(session) : "—"],
    ["Where it stopped", !finished || !session ? "—" : failedService ? `${serviceLabel(failedService)}: ${describeFailure(session!, failedService).tag}` : session.diagnosis ? "It did not stop" : "Not checked yet"],
    ["Evidence-based diagnosis", !finished || !session?.diagnosis ? "—" : session.diagnosis.title],
  ];

  return (
    <div className="page-stack live-page">
      <div className="page-heading slim"><h1>Send one payment. Watch what happens.</h1><p>Choose what should go wrong, then follow the real payment through every service.</p></div>
      {!session && phase === "idle" && <ReadinessNotice readiness={readiness} onCheck={onCheck} onStartNew={onStartNew} />}
      <form className="live-setup" onSubmit={submit}>
        <PaymentForm value={details} disabled={running} onChange={setDetails} />
        <section className="card scenario-card">
          <div className="card-header"><div><h2>2. What should happen?</h2></div></div>
          <ScenarioPicker scenarios={scenarios} value={scenarioId} disabled={running} onChange={setScenarioId} />
          {unfinished ? (
            <div className="start-blocked"><p>The current case is not finished. Open the investigation, or start again.</p><button type="button" className="button secondary" onClick={onStartNew}><RotateCcw size={16} />Start new demo</button></div>
          ) : (
            <button className="button primary start" data-testid="start" disabled={running || scenarios.length === 0 || (!session && ["blocked", "unreachable"].includes(readiness.status))}>
              {running ? <><LoaderCircle className="spin" size={18} />{phase === "running" ? "Payment is running…" : "Getting ready…"}</> : <><Play size={18} />Start payment</>}
            </button>
          )}
        </section>
      </form>

      <section className="card live-diagram" ref={diagram}>
        <div className="card-header">
          <div><h2>The payment, stage by stage</h2></div>
          <div className="replay-actions">
            {replay !== null && !live && <button className="button secondary compact" onClick={() => onReplay(null)}><SkipForward size={14} />Skip replay</button>}
            {finished && journey.length > 0 && <button className="button secondary compact" onClick={() => onReplay(1)}><RotateCcw size={14} />Replay again</button>}
          </div>
        </div>
        {running && (
          <div className="now now-info" role="status" data-testid="running">
            <LoaderCircle className="spin" size={22} />
            <div><strong>{live ? `${runningMessage(session, evidence)}…` : phase === "checking" ? "Checking that everything is ready…" : "Saving the case…"}</strong><span>{live ? "This is the real payment, live. A stuck service can take up to 30 seconds." : "The payment starts in a moment."}</span></div>
            {live && <b className="counter">{seconds} s</b>}
          </div>
        )}
        {current && (
          <div className={`now now-${current.tone}`} data-testid="replay-now">
            <Badge tone="info">REPLAY</Badge>
            <div><strong>{current.service}: {current.what}</strong><span>Slow replay of saved events. This really happened at {formatTime(current.time)}.</span></div>
          </div>
        )}
        {finished && (
          <div className={`now now-${result.tone}`} data-testid="outcome">
            <div><strong>{result.title}</strong><span>{result.text}{isSealed(session) && session?.diagnosis ? " The real fault is still hidden." : ""}</span></div>
            {session?.diagnosis && <button className="button primary" onClick={onInvestigate}>Open investigation <ArrowRight size={16} /></button>}
          </div>
        )}
        <StageDiagram stages={stages} />
      </section>

      <div className="live-facts">{facts.map(([name, value]) => <div className="card" key={name}><span>{name}</span><strong>{value}</strong></div>)}</div>
      <JourneyTimeline events={live ? [] : visible} total={live ? 0 : journey.length} follow={replay !== null} emptyText={live ? "The saved events are replayed here when the payment stops." : "Start a payment to see its events here."} />
    </div>
  );
}
