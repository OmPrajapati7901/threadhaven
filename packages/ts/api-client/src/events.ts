import type { RunEvent } from "./gen";

export type RunEventType = RunEvent["type"];

// Typed as a record over every event type so adding an event to the union fails typecheck here
// until it is listed, keeping the runtime check in step with the generated union.
const KNOWN_TYPES: Record<RunEventType, true> = {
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

function isRunEventType(value: unknown): value is RunEventType {
  return typeof value === "string" && Object.hasOwn(KNOWN_TYPES, value);
}

/** Parse an SSE `data` string into a RunEvent; throws when it is not JSON or `type` is unknown. */
export function parseRunEvent(data: string): RunEvent {
  const parsed: unknown = JSON.parse(data);
  const type =
    typeof parsed === "object" && parsed !== null ? (parsed as { type?: unknown }).type : undefined;
  if (!isRunEventType(type)) {
    throw new Error(`Unknown run event type: ${String(type)}`);
  }
  return parsed as RunEvent;
}
