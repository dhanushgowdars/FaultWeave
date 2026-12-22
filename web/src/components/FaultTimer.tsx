import { Timer } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { TIMER_WARNING_SECONDS } from "../lib/demoCase";

export function FaultTimer({ deadline, onEnd }: { deadline: number; onEnd: () => void }) {
  const [now, setNow] = useState(() => Date.now());
  const ended = useRef(false);
  const left = Math.max(0, Math.ceil((deadline - now) / 1000));

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (left > 0 || ended.current) return;
    ended.current = true;
    onEnd();
  }, [left, onEnd]);

  const warning = left <= TIMER_WARNING_SECONDS;
  const clock = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  return (
    <span className={warning ? "pill pill-danger" : "pill pill-warning"} data-testid="fault-timer" title="The simulated fault ends by itself after 15 minutes. Apply the fix before that.">
      <Timer size={15} />{warning ? `Only ${clock} left to fix` : `Time left to fix: ${clock}`}
    </span>
  );
}
