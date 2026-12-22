import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, RotateCcw } from "lucide-react";

import { ApiError, FaultWeaveApi } from "./api/client";
import type {
  AssistantResponse,
  DemoScenario,
  DemoSession,
  IntelligenceResult,
  PageName,
  PaymentFormValue,
  TransferEvidence,
} from "./api/types";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { FaultTimer } from "./components/FaultTimer";
import { ServicesBadge } from "./components/ServicesBadge";
import { Sidebar } from "./components/Sidebar";
import { faultDeadline, isRunning, isSealed, isUnfinished } from "./lib/demoCase";
import { ACTIVE_CASE_KEY, clearCurrentDemo, readCurrentCaseIds, rememberCurrentCase } from "./lib/demoHistory";
import { friendlyError, NO_GATEWAY } from "./lib/errors";
import { buildJourney } from "./lib/journey";
import { latestEvidence } from "./lib/presentation";
import { DemoPage, type ReadinessState, type RunPhase } from "./pages/DemoPage";
import { EvaluationPage } from "./pages/EvaluationPage";
import { EvidencePage } from "./pages/EvidencePage";
import { IntelligencePage } from "./pages/IntelligencePage";
import { InvestigationPage } from "./pages/InvestigationPage";
import { LoginPage } from "./pages/LoginPage";
import { OverviewPage } from "./pages/OverviewPage";

const TOKEN_KEY = "faultweave.engineer.token";
const PAGE_KEY = "faultweave.page";
const REPLAY_MS = 1500;
const PROGRESS_MS = 700;
/** A payment that is still running after this long was interrupted. */
const INTERRUPTED_MS = 90_000;
const CASE_PAGES: PageName[] = ["investigation", "evidence", "intelligence"];
const PAGE_TITLES: Record<PageName, string> = {
  overview: "Overview",
  demo: "Live demonstration",
  investigation: "Investigation",
  evidence: "Case evidence",
  intelligence: "Intelligence",
  evaluation: "Evaluation",
};

function savedPage(): PageName {
  const saved = sessionStorage.getItem(PAGE_KEY);
  return saved !== null && saved in PAGE_TITLES ? (saved as PageName) : "overview";
}

export default function App() {
  const [token, setToken] = useState<string | null>(() => sessionStorage.getItem(TOKEN_KEY));
  const api = useMemo(() => new FaultWeaveApi(token), [token]);
  const [page, setPage] = useState<PageName>(savedPage);
  const [scenarios, setScenarios] = useState<DemoScenario[]>([]);
  const [sessions, setSessions] = useState<DemoSession[]>([]);
  const [session, setSession] = useState<DemoSession | null>(null);
  const [evidence, setEvidence] = useState<TransferEvidence | null>(null);
  const [assistant, setAssistant] = useState<AssistantResponse | null>(null);
  const [intelligence, setIntelligence] = useState<IntelligenceResult | null>(null);
  const [phase, setPhase] = useState<RunPhase>("idle");
  const [runStartedAt, setRunStartedAt] = useState<number | null>(null);
  const [replay, setReplay] = useState<number | null>(null);
  const [readiness, setReadiness] = useState<ReadinessState>({ status: "checking", value: null, message: null });
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [approvalNote, setApprovalNote] = useState("I checked the failure, the money and the health check. Resume the same payment.");
  // Answers for a case that is no longer open must be ignored.
  const openCase = useRef<string | null>(null);

  const handleFailure = useCallback((caught: unknown) => {
    setError(friendlyError(caught));
    setNotice(null);
    if (caught instanceof ApiError && caught.status === 401) {
      // The case stays remembered, so it opens again after the next login.
      sessionStorage.removeItem(TOKEN_KEY);
      setToken(null);
    }
  }, []);

  const showCase = useCallback((next: DemoSession | null, nextEvidence: TransferEvidence | null) => {
    openCase.current = next?.session_id ?? null;
    setSession(next);
    setEvidence(nextEvidence);
    setAssistant(next?.snapshots.assistant ?? null);
    setIntelligence(next?.snapshots.intelligence ?? null);
    setReplay(null);
  }, []);

  const loadCase = useCallback(async (sessionId: string) => {
    const restored = await api.getSession(sessionId);
    const restoredEvidence = restored.transfer_id
      ? await api.evidence(restored.transfer_id).catch((caught: unknown) => {
          if (caught instanceof ApiError && caught.status === 401) throw caught;
          return latestEvidence(restored);
        })
      : latestEvidence(restored);
    return { restored, restoredEvidence };
  }, [api]);

  const refreshHistory = useCallback(async () => {
    const found = await Promise.all(
      readCurrentCaseIds().map((id) =>
        api.getSession(id).catch((caught: unknown) => {
          if (caught instanceof ApiError && caught.status === 404) return null;
          throw caught;
        }),
      ),
    );
    setSessions(found.filter((item): item is DemoSession => item !== null && item.transfer_id !== null));
  }, [api]);

  const checkReadiness = useCallback(async () => {
    setReadiness({ status: "checking", value: null, message: null });
    try {
      const value = await api.readiness();
      setReadiness({ status: value.ready ? "ready" : "blocked", value, message: null });
      return value.ready;
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) handleFailure(caught);
      setReadiness({ status: "unreachable", value: null, message: friendlyError(caught) });
      return false;
    }
  }, [api, handleFailure]);

  /** Runs in the background. A mystery case waits until the real cause is revealed. */
  const loadExplanation = useCallback(async (target: DemoSession) => {
    if (isSealed(target) || !target.transfer_id) return;
    try {
      const result = await api.analyze(target.session_id);
      if (openCase.current !== target.session_id) return;
      setAssistant(result.assistant);
      setIntelligence(result.intelligence);
      setSession((value) =>
        value?.session_id === target.session_id
          ? { ...value, analysis_status: result.session.analysis_status, snapshots: { ...value.snapshots, assistant: result.assistant, intelligence: result.intelligence } }
          : value,
      );
    } catch {
      // The explanation is optional. The case and its diagnosis do not depend on it.
    }
  }, [api]);

  useEffect(() => sessionStorage.setItem(PAGE_KEY, page), [page]);

  // Open the page: scenarios, remembered cases and the current case.
  useEffect(() => {
    if (!token) return;
    let active = true;
    setLoaded(false);
    (async () => {
      try {
        const values = await api.scenarios();
        if (!active) return;
        setScenarios(values);
        await refreshHistory();
        const remembered = sessionStorage.getItem(ACTIVE_CASE_KEY);
        if (remembered) {
          const { restored, restoredEvidence } = await loadCase(remembered);
          if (active) showCase(restored, restoredEvidence);
        }
      } catch (caught) {
        if (!active) return;
        if (caught instanceof ApiError && caught.status === 404) sessionStorage.removeItem(ACTIVE_CASE_KEY);
        handleFailure(caught);
      } finally {
        if (active) setLoaded(true);
      }
    })();
    return () => { active = false; };
  }, [api, handleFailure, loadCase, refreshHistory, showCase, token]);

  const hasCase = session !== null;
  useEffect(() => {
    if (token && loaded && page === "demo" && !hasCase && phase === "idle") void checkReadiness();
    // Only when the page opens or the case is closed, not on every phase change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, loaded, page, hasCase, checkReadiness]);

  // After a refresh, follow a payment that is still running on the server.
  const interruptedId = phase === "idle" && isRunning(session) ? session!.session_id : null;
  useEffect(() => {
    if (!interruptedId || !token) return;
    let active = true;
    const startedAt = Date.parse(session!.updated_at);
    setRunStartedAt(startedAt);
    const timer = window.setInterval(async () => {
      try {
        const { restored, restoredEvidence } = await loadCase(interruptedId);
        if (!active) return;
        if (!isRunning(restored)) {
          showCase(restored, restoredEvidence);
          await refreshHistory();
          void loadExplanation(restored);
        } else if (Date.now() - startedAt > INTERRUPTED_MS) {
          setError("This payment was interrupted and did not finish. Press Start new demo.");
        }
      } catch (caught) {
        if (active) handleFailure(caught);
      }
    }, 1500);
    return () => { active = false; window.clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interruptedId, token]);

  // Slow replay of the saved events.
  const journeyLength = useMemo(() => buildJourney(session, evidence).length, [session, evidence]);
  useEffect(() => {
    if (replay === null) return;
    const timer = window.setTimeout(() => setReplay((value) => (value === null || value >= journeyLength ? null : value + 1)), REPLAY_MS);
    return () => window.clearTimeout(timer);
  }, [replay, journeyLength]);

  async function login(username: string, password: string) {
    setBusy(true);
    setError(null);
    try {
      const response = await api.login(username, password);
      if (response.role !== "engineer") throw new Error("This page needs the engineer login.");
      sessionStorage.setItem(TOKEN_KEY, response.access_token);
      setToken(response.access_token);
    } catch (caught) {
      setError(caught instanceof ApiError && caught.status === 401 ? "The username or password is not correct." : friendlyError(caught));
    } finally {
      setBusy(false);
    }
  }

  /** Read real progress while the payment runs. Never used for a mystery case. */
  function followProgress(running: DemoSession) {
    let active = true;
    (async () => {
      let transferId: string | null = null;
      while (active) {
        try {
          transferId ??= await api.findTransferId(running.transfer.idempotency_key);
          if (transferId) {
            const progress = await api.evidence(transferId);
            if (active) setEvidence(progress);
          }
        } catch {
          // Progress is only extra information. The payment itself reports real errors.
        }
        await new Promise((resolve) => window.setTimeout(resolve, PROGRESS_MS));
      }
    })();
    return () => { active = false; };
  }

  async function runWorkflow(value: PaymentFormValue) {
    let created: DemoSession | null = null;
    let stopFollowing = () => {};
    setError(null);
    setNotice(null);
    sessionStorage.removeItem(ACTIVE_CASE_KEY);
    showCase(null, null);
    setPhase("checking");
    try {
      if (!(await checkReadiness())) {
        window.scrollTo({ top: 0, behavior: "smooth" });
        return;
      }
      setPhase("preparing");
      created = await api.createSession(value);
      rememberCurrentCase(created.session_id);
      showCase(created, null);
      if (value.mode === "MYSTERY" || created.scenario.fault_id) {
        created = await api.arm(created.session_id);
        setSession(created);
      }
      setRunStartedAt(Date.now());
      setPhase("running");
      if (value.mode === "CONTROLLED") stopFollowing = followProgress(created);
      const executed = await api.execute(created.session_id);
      stopFollowing();
      setSession(executed.session);
      setEvidence(executed.evidence);
      setReplay(1);
      setPhase("idle");
      void loadExplanation(executed.session);
      await refreshHistory();
    } catch (caught) {
      stopFollowing();
      handleFailure(caught);
      if (created && !(caught instanceof ApiError && caught.status === 401)) {
        // Show what the server really saved, not what the page last saw.
        await loadCase(created.session_id).then(({ restored, restoredEvidence }) => showCase(restored, restoredEvidence)).catch(() => undefined);
      }
    } finally {
      setPhase("idle");
    }
  }

  async function startNew() {
    setConfirming(false);
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.startNew(session?.session_id ?? null);
      sessionStorage.removeItem(ACTIVE_CASE_KEY);
      showCase(null, null);
      setPage("demo");
      window.scrollTo({ top: 0, behavior: "smooth" });
      await refreshHistory();
      if (!hasCase) await checkReadiness();
    } catch (caught) {
      handleFailure(caught);
    } finally {
      setBusy(false);
    }
  }

  const refreshCase = useCallback(async () => {
    if (!openCase.current) return;
    try {
      const { restored, restoredEvidence } = await loadCase(openCase.current);
      if (openCase.current === restored.session_id) showCase(restored, restoredEvidence);
    } catch (caught) {
      handleFailure(caught);
    }
  }, [handleFailure, loadCase, showCase]);

  async function selectSession(selected: DemoSession) {
    setBusy(true);
    setError(null);
    try {
      const { restored, restoredEvidence } = await loadCase(selected.session_id);
      showCase(restored, restoredEvidence);
      sessionStorage.setItem(ACTIVE_CASE_KEY, restored.session_id);
    } catch (caught) {
      handleFailure(caught);
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      setSession(await api.approve(session.session_id, approvalNote));
      await refreshHistory();
    } catch (caught) {
      handleFailure(caught);
    } finally {
      setBusy(false);
    }
  }

  async function recover() {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      const recovered = await api.recover(session.session_id);
      setSession(recovered.session);
      setEvidence(recovered.evidence);
      void loadExplanation(recovered.session);
      await refreshHistory();
    } catch (caught) {
      handleFailure(caught);
    } finally {
      setBusy(false);
    }
  }

  async function exportEvidence() {
    if (!session?.transfer_id) return;
    try {
      const payload = await api.exportEvidence(session.transfer_id);
      const url = URL.createObjectURL(new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `faultweave-evidence-${session.transfer_id}.json`;
      link.click();
      URL.revokeObjectURL(url);
      setNotice("The case file was downloaded.");
    } catch (caught) {
      handleFailure(caught);
    }
  }

  function navigate(target: PageName) {
    setPage(CASE_PAGES.includes(target) && sessions.length === 0 ? "demo" : target);
    window.scrollTo({ top: 0 });
  }

  function logout() {
    sessionStorage.removeItem(TOKEN_KEY);
    clearCurrentDemo();
    setSessions([]);
    showCase(null, null);
    setError(null);
    setNotice(null);
    setPage("overview");
    setToken(null);
  }

  if (!token) return <LoginPage onLogin={login} error={error} busy={busy} />;

  const working = phase !== "idle" || interruptedId !== null;
  const deadline = faultDeadline(session);
  const askToStartNew = () => (isUnfinished(session) ? setConfirming(true) : void startNew());

  return (
    <div className="app-shell">
      <Sidebar page={page} onNavigate={navigate} onLogout={logout} caseCount={sessions.length} />
      <main className="app-main">
        <header className="topbar">
          <strong>{PAGE_TITLES[page]}</strong>
          <div className="topbar-status">
            {deadline !== null && <FaultTimer key={deadline} deadline={deadline} onEnd={refreshCase} />}
            <ServicesBadge paused={working} />
            <button className="button secondary compact" data-testid="start-new" onClick={askToStartNew} disabled={working || busy}><RotateCcw size={14} />Start new demo</button>
          </div>
        </header>
        {confirming && (
          <div className="global-message confirm" role="alertdialog" aria-label="Start a new demo">
            <AlertTriangle size={18} /><span>The current case is not finished. It will be closed without recovery.</span>
            <button className="button primary compact" onClick={startNew} autoFocus>Close it and start again</button>
            <button className="button secondary compact" onClick={() => setConfirming(false)}>Keep this case</button>
          </div>
        )}
        {error && <div className="global-message error" role="alert"><AlertTriangle size={18} /><span>{error}</span>{error === NO_GATEWAY && <button onClick={() => window.location.reload()}>Reload</button>}<button onClick={() => setError(null)}>Close</button></div>}
        {notice && <div className="global-message success" role="status"><CheckCircle2 size={18} /><span>{notice}</span><button onClick={() => setNotice(null)}>Close</button></div>}
        <div className="page-container">
          <ErrorBoundary key={page}>
            {page === "overview" && <OverviewPage onNavigate={navigate} caseCount={sessions.length} />}
            {page === "demo" && (
              <DemoPage
                scenarios={loaded ? scenarios : []} session={session} evidence={evidence}
                phase={interruptedId ? "running" : phase} runStartedAt={runStartedAt} replay={replay} readiness={readiness}
                onRun={runWorkflow} onReplay={setReplay} onCheck={checkReadiness} onStartNew={askToStartNew}
                onInvestigate={() => navigate("investigation")}
              />
            )}
            {page === "investigation" && <InvestigationPage session={session} evidence={evidence} assistant={assistant} intelligence={intelligence} approvalNote={approvalNote} onApprovalNote={setApprovalNote} onApprove={approve} onRecover={recover} onOpenDemo={() => navigate("demo")} busy={busy} />}
            {page === "evidence" && <EvidencePage sessions={sessions} selected={session} evidence={evidence} onSelect={selectSession} onExport={exportEvidence} onOpenDemo={() => navigate("demo")} />}
            {page === "intelligence" && <IntelligencePage intelligence={intelligence} assistant={assistant} evidence={evidence} />}
            {page === "evaluation" && <EvaluationPage />}
          </ErrorBoundary>
        </div>
      </main>
    </div>
  );
}
