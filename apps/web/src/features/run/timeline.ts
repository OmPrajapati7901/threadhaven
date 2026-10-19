import type { RunEvent, RunState } from "@threadhaven/api-client";

export type TimelineItem =
  | { kind: "state"; seq: number; state: RunState }
  | {
      kind: "tool";
      seq: number;
      toolCallId: string;
      tool: string;
      status: "running" | "ok" | "failed";
      summary?: string;
    }
  | { kind: "error"; seq: number; message: string };

export interface TimelineState {
  lastSeq: number;
  runState: RunState | null;
  items: TimelineItem[];
  segments: { stepId: string; text: string }[];
  finalText: string | null;
  citations: { file: string; snippet: string }[];
  done: boolean;
}

export const initialTimeline: TimelineState = {
  lastSeq: 0,
  runState: null,
  items: [],
  segments: [],
  finalText: null,
  citations: [],
  done: false,
};

type ToolEvent = Extract<RunEvent, { type: "tool.started" | "tool.completed" }>;

function toolItems(items: TimelineItem[], event: ToolEvent): TimelineItem[] {
  const existing = items.find(
    (item) => item.kind === "tool" && item.toolCallId === event.tool_call_id,
  );
  if (event.type === "tool.started") {
    const row: TimelineItem = {
      kind: "tool",
      seq: existing?.seq ?? event.seq,
      toolCallId: event.tool_call_id,
      tool: event.tool,
      status: "running",
    };
    return existing ? items.map((item) => (item === existing ? row : item)) : [...items, row];
  }
  return items.map((item) =>
    item === existing && item.kind === "tool"
      ? { ...item, status: event.ok ? "ok" : "failed", summary: event.summary }
      : item,
  );
}

function appendDelta(
  state: TimelineState,
  event: Extract<RunEvent, { type: "message.delta" }>,
): TimelineState["segments"] {
  const stepId = event.step_id ?? event.message_id;
  const existing = state.segments.find((segment) => segment.stepId === stepId);
  return existing
    ? state.segments.map((segment) =>
        segment === existing ? { ...segment, text: segment.text + event.text } : segment,
      )
    : [...state.segments, { stepId, text: event.text }];
}

export function applyEvent(state: TimelineState, event: RunEvent): TimelineState {
  if (event.seq <= state.lastSeq) return state;
  const next = { ...state, lastSeq: event.seq };
  switch (event.type) {
    case "run.state_changed":
      return {
        ...next,
        runState: event.to_state,
        items: [...state.items, { kind: "state", seq: event.seq, state: event.to_state }],
      };
    case "tool.started":
    case "tool.completed":
      return { ...next, items: toolItems(state.items, event) };
    case "error":
      return {
        ...next,
        items: [...state.items, { kind: "error", seq: event.seq, message: event.message }],
      };
    case "message.delta":
      return { ...next, segments: appendDelta(state, event) };
    case "step.discarded":
      return {
        ...next,
        segments: state.segments.filter((segment) => segment.stepId !== event.step_id),
      };
    case "message.completed":
      return { ...next, finalText: event.text, citations: event.citations ?? [] };
    case "run.completed":
      return { ...next, done: true };
    case "usage.updated":
      return next;
  }
}

export function answerText(state: TimelineState): string {
  return state.finalText ?? state.segments.map((segment) => segment.text).join("");
}
