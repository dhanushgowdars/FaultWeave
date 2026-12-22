import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { DemoScenario } from "../api/types";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { ApiError } from "../api/client";
import { friendlyError } from "../lib/errors";
import { DemoPage, type ReadinessState } from "./DemoPage";

const scenarios = [["normal-transfer", null], ["payment-service-unavailable", "payment"], ["account-response-timeout", "payment->account"], ["ledger-service-unavailable", "ledger"]]
  .map(([scenario_id, target]) => ({ scenario_id, target, title: scenario_id, summary: "" })) as unknown as DemoScenario[];

function show(readiness: Partial<ReadinessState>) {
  const onRun = vi.fn();
  const nothing = vi.fn();
  render(<DemoPage scenarios={scenarios} session={null} evidence={null} phase="idle" runStartedAt={null} replay={null} readiness={{ status: "ready", value: null, message: null, ...readiness }} onRun={onRun} onReplay={nothing} onCheck={nothing} onStartNew={nothing} onInvestigate={nothing} />);
  return onRun;
}

describe("live demonstration page", () => {
  it("blocks the start and says what to do when the bridge is off and a fault is active", () => {
    show({ status: "blocked", value: { ready: false, problems: [], telemetry_bridge: { status: "NOT_RUNNING", message: "" }, database_check: "WORKING", fault_active: true } });
    expect(screen.getByTestId("not-ready")).toHaveTextContent(/telemetry bridge is not running.*live_telemetry_bridge\.py.*earlier demo is still active/i);
    expect(screen.getByTestId("start")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start new demo" })).toBeEnabled();
  });

  it("never sends a recipient account, so the server creates a new one", () => {
    const onRun = show({});
    fireEvent.click(screen.getByLabelText("Account does not reply"));
    fireEvent.click(screen.getByTestId("start"));
    expect(onRun.mock.calls[0][0]).toMatchObject({ mode: "CONTROLLED", scenario_id: "account-response-timeout", amount_minor: 100000 });
    expect(onRun.mock.calls[0][0]).not.toHaveProperty("destination_account_number");
  });

  it("does not choose the fault for a mystery run", () => {
    const onRun = show({});
    fireEvent.click(screen.getByRole("button", { name: /mystery fault/i }));
    fireEvent.click(screen.getByTestId("start"));
    expect(onRun.mock.calls[0][0].mode).toBe("MYSTERY");
    expect(onRun.mock.calls[0][0]).not.toHaveProperty("scenario_id");
  });
});

describe("clear errors", () => {
  it("explains a lost login, a stopped gateway and a stopped service", () => {
    expect(friendlyError(new ApiError("Invalid token", 401))).toMatch(/login ended/i);
    expect(friendlyError(new ApiError("", 0))).toMatch(/docker desktop/i);
    expect(friendlyError(new ApiError("", 500))).toMatch(/cannot reach the FaultWeave gateway/i);
    expect(friendlyError(new ApiError("Required backend service is unavailable", 503))).toMatch(/service has stopped/i);
  });

  it("shows a message and not a blank page when a page breaks", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const Broken = () => { throw new Error("boom"); };
    render(<ErrorBoundary><Broken /></ErrorBoundary>);
    expect(screen.getByRole("alert")).toHaveTextContent(/could not be shown/i);
    vi.restoreAllMocks();
  });
});
