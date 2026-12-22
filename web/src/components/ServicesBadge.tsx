import { useEffect, useState } from "react";

const SERVICES: Array<[string, string]> = [
  ["Gateway", "/health/ready"],
  ["Authentication", "/service-health/authentication"],
  ["Transaction", "/service-health/transaction"],
  ["Payment", "/service-health/payment"],
  ["Account", "/service-health/account"],
  ["Ledger", "/service-health/ledger"],
];

async function responds(path: string) {
  try {
    const response = await fetch(path, { signal: AbortSignal.timeout(4000), cache: "no-store" });
    return response.ok && ((await response.json()) as { status?: string }).status === "up";
  } catch {
    return false;
  }
}

/** Counts services that answer right now. Responding is not the same as working correctly. */
export function ServicesBadge({ paused }: { paused: boolean }) {
  const [silent, setSilent] = useState<string[] | null>(null);

  useEffect(() => {
    if (paused) return;
    let active = true;
    async function check() {
      const results = await Promise.all(SERVICES.map(([, path]) => responds(path)));
      if (active) setSilent(SERVICES.filter((_, index) => !results[index]).map(([name]) => name));
    }
    void check();
    const timer = window.setInterval(check, 15000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [paused]);

  // During a payment the last answer would be out of date, so it is not shown.
  if (paused) return null;
  if (silent === null) return <span className="pill pill-neutral">Checking services…</span>;
  const count = SERVICES.length - silent.length;
  return (
    <span className={silent.length ? "pill pill-danger" : "pill pill-success"} data-testid="services" title={silent.length ? `No answer from: ${silent.join(", ")}` : "Each service answered just now. A service can answer and still have a fault."}>
      <i />{silent.length > 0 && silent.length < 3 ? `${silent.join(" and ")} not responding` : `${count} of ${SERVICES.length} services responding`}
    </span>
  );
}
