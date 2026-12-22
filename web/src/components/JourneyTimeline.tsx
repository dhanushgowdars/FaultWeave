import { useEffect, useRef } from "react";

import type { JourneyEvent } from "../lib/journey";
import { formatTime } from "../lib/presentation";
import { Badge } from "./ui";

export function JourneyTimeline({ events, total, follow, emptyText }: { events: JourneyEvent[]; total: number; follow: boolean; emptyText: string }) {
  const list = useRef<HTMLOListElement>(null);

  const wasFollowing = useRef(false);

  // Keep the newest event in view, also when the replay is skipped to its end.
  useEffect(() => {
    if ((follow || wasFollowing.current) && list.current) list.current.scrollTop = list.current.scrollHeight;
    wasFollowing.current = follow;
  }, [events.length, follow]);

  return (
    <section className="card journey">
      <div className="card-header">
        <div><h2>What happened, in order</h2><p>Saved events with their real times.</p></div>
        <Badge tone={total ? "info" : "neutral"}>{events.length === total ? `${total} events` : `${events.length} of ${total} events`}</Badge>
      </div>
      {events.length === 0 ? <p className="journey-empty">{emptyText}</p> : (
        <ol ref={list} tabIndex={0} aria-label="Saved events">
          {events.map((event, index) => (
            <li key={event.key} className={`journey-${event.tone}`}>
              <span className="journey-number">{index + 1}</span>
              <time dateTime={event.time}>{formatTime(event.time)}</time>
              <div>
                <strong>{event.service}: {event.title}</strong>
                <p>{event.what}</p>
                <p className="why"><b>Why it matters:</b> {event.why}</p>
              </div>
              <Badge tone={event.tone}>{event.result}</Badge>
            </li>
          ))}
        </ol>
      )}
      {events.length > 0 && (
        <details className="technical">
          <summary>Technical details</summary>
          <p>This is a simulation. The bank, the accounts and the fault are not real. In the investigation, "Apply fix" removes the simulated fault; it does not repair real hardware or software.</p>
          <div className="technical-table"><table>
            <thead><tr><th>#</th><th>Saved step</th><th>Saved text</th><th>Event ID</th><th>Request ID</th></tr></thead>
            <tbody>{events.map((event, index) => <tr key={event.key}><td>{index + 1}</td><td>{event.action} · {event.status}</td><td>{event.rawText}</td><td><code>{event.eventId ?? "—"}</code></td><td><code>{event.requestId ?? "—"}</code></td></tr>)}</tbody>
          </table></div>
        </details>
      )}
    </section>
  );
}
