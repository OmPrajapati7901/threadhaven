import { parseRunEvent, type RunEvent } from "@threadhaven/api-client";
import { useEffect, useState } from "react";
import { applyEvent, initialTimeline, type TimelineState } from "./timeline.ts";

const EVENT_TYPES: Record<RunEvent["type"], true> = {
  "run.state_changed": true,
  "message.delta": true,
  "message.completed": true,
  "tool.started": true,
  "tool.completed": true,
  "usage.updated": true,
  error: true,
  "run.completed": true,
  "step.discarded": true,
};

export function useRunEvents(runId: string | null): TimelineState {
  const [snapshot, setSnapshot] = useState({ runId, timeline: initialTimeline });
  useEffect(() => {
    setSnapshot({ runId, timeline: initialTimeline });
    if (runId === null) return;
    const source = new EventSource(`/api/v1/runs/${runId}/events`);
    let active = true;
    function close(): void {
      if (!active) return;
      active = false;
      source.close();
    }
    function receive(frame: Event): void {
      if (!active || !(frame instanceof MessageEvent) || typeof frame.data !== "string") return;
      let event: RunEvent;
      try {
        event = parseRunEvent(frame.data);
      } catch {
        return; // Unknown event versions and invalid JSON are deliberately skipped.
      }
      setSnapshot((previous) => ({ runId, timeline: applyEvent(previous.timeline, event) }));
      if (event.type === "run.completed") close();
    }
    const types = Object.keys(EVENT_TYPES);
    for (const type of types) source.addEventListener(type, receive);
    return () => {
      close();
      for (const type of types) source.removeEventListener(type, receive);
    };
  }, [runId]);
  return snapshot.runId === runId ? snapshot.timeline : initialTimeline;
}
