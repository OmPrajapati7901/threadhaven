import type { FileCitation, RunEvent, RunState } from "@threadhaven/api-client";
import { describe, expect, it } from "vitest";
import {
  answerText,
  applyEvent,
  initialTimeline,
  type TimelineItem,
  type TimelineState,
} from "./timeline.ts";

// Events as the P0-18 loop emits them: a delta's step_id is also its provisional message_id;
// message.completed has the stored id and citations; step.discarded names the step in step_id.
const RUN = "019a0000-0000-7000-8000-000000000001";
const MODEL_STEP_1 = "019a0000-0000-7000-8000-0000000000a1";
const TOOL_STEP = "019a0000-0000-7000-8000-0000000000a2";
const FAILED_STEP = "019a0000-0000-7000-8000-0000000000a3";
const ANSWER_STEP = "019a0000-0000-7000-8000-0000000000a4";
const STORED_MESSAGE = "019a0000-0000-7000-8000-0000000000b1";
const LEASES: FileCitation = { file: "leases.md", snippet: "The [renewal] date is 1 March" };
const ANSWER = "Your lease renews on 1 March, see leases.md.";
const args_preview = { query: "renewal" };

function envelope(seq: number, stepId: string | null = null) {
  return { v: 1 as const, run_id: RUN, seq, ts: "2026-10-19T09:00:00Z", step_id: stepId };
}

function changed(seq: number, from: RunState | null, to: RunState): RunEvent {
  return { ...envelope(seq), type: "run.state_changed", from_state: from, to_state: to };
}

function delta(seq: number, stepId: string, text: string): RunEvent {
  return { ...envelope(seq, stepId), type: "message.delta", message_id: stepId, text };
}

function toolStarted(seq: number, id: string, tool = "kb.search"): RunEvent {
  return {
    ...envelope(seq, TOOL_STEP),
    type: "tool.started",
    tool_call_id: id,
    tool,
    args_preview,
  };
}

function toolCompleted(seq: number, id: string, ok: boolean, summary: string): RunEvent {
  return { ...envelope(seq, TOOL_STEP), type: "tool.completed", tool_call_id: id, ok, summary };
}

function completed(seq: number, text: string, citations?: FileCitation[]): RunEvent {
  const base = { ...envelope(seq, ANSWER_STEP), type: "message.completed" as const };
  const message = { ...base, message_id: STORED_MESSAGE, text };
  return citations === undefined ? message : { ...message, citations };
}

function discarded(seq: number, stepId: string): RunEvent {
  return { ...envelope(seq, stepId), type: "step.discarded", reason: "provider_error" };
}

function usage(seq: number): RunEvent {
  return { ...envelope(seq, ANSWER_STEP), type: "usage.updated", tokens_in: 30, tokens_out: 10 };
}

function failure(seq: number, message: string): RunEvent {
  return { ...envelope(seq), type: "error", category: "provider", message, retryable: false };
}

function runCompleted(seq: number): RunEvent {
  return { ...envelope(seq), type: "run.completed", outcome: "completed" };
}

// queued -> running, a kb.search call, the answer streamed in two deltas, then completion.
const SCRIPTED_RUN: RunEvent[] = [
  changed(1, null, "queued"),
  changed(2, "queued", "running"),
  toolStarted(3, "call_1"),
  toolCompleted(4, "call_1", true, "3 hits"),
  delta(5, ANSWER_STEP, "Your lease renews on 1 March, "),
  delta(6, ANSWER_STEP, "see leases.md."),
  usage(7),
  completed(8, ANSWER, [LEASES]),
  changed(9, "running", "completed"),
  runCompleted(10),
];

const KB_SEARCH_OK: TimelineItem = {
  kind: "tool",
  seq: 3,
  toolCallId: "call_1",
  tool: "kb.search",
  status: "ok",
  summary: "3 hits",
};

const EMPTY: TimelineState = {
  lastSeq: 0,
  runState: null,
  items: [],
  segments: [],
  finalText: null,
  citations: [],
  done: false,
};

function applyAll(events: RunEvent[], from: TimelineState = initialTimeline): TimelineState {
  return events.reduce(applyEvent, from);
}

function deepFreeze<T>(value: T): T {
  if (typeof value === "object" && value !== null && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const child of Object.values(value)) {
      deepFreeze(child);
    }
  }
  return value;
}

describe("applyEvent over a scripted run", () => {
  it("starts from an empty timeline, before any seq, with no answer", () => {
    expect(initialTimeline).toEqual(EMPTY);
    expect(answerText(initialTimeline)).toBe("");
  });

  it("gives the expected items, answer and citations", () => {
    const state = applyAll(SCRIPTED_RUN);

    expect(state.items).toEqual([
      { kind: "state", seq: 1, state: "queued" },
      { kind: "state", seq: 2, state: "running" },
      KB_SEARCH_OK,
      { kind: "state", seq: 9, state: "completed" },
    ]);
    expect(state.segments).toEqual([{ stepId: ANSWER_STEP, text: ANSWER }]);
    expect(state.finalText).toBe(ANSWER);
    expect(state.citations).toEqual([LEASES]);
    expect(state.runState).toBe("completed");
    expect(state.lastSeq).toBe(10);
    expect(state.done).toBe(true);
    expect(answerText(state)).toBe(ANSWER);
  });

  it("shows a running tool row and the streamed text mid-run", () => {
    const state = applyAll(SCRIPTED_RUN.slice(0, 5));

    expect(state.items.at(-1)).toEqual(KB_SEARCH_OK);
    expect(applyAll(SCRIPTED_RUN.slice(0, 3)).items.at(-1)).toEqual({
      ...KB_SEARCH_OK,
      status: "running",
      summary: undefined,
    });
    expect(state.runState).toBe("running");
    expect(state.finalText).toBeNull();
    expect(state.done).toBe(false);
    expect(answerText(state)).toBe("Your lease renews on 1 March, ");
  });

  it("marks a failed tool call and adds an error item", () => {
    const state = applyAll([
      changed(1, null, "queued"),
      changed(2, "queued", "running"),
      toolStarted(3, "call_9", "read_file"),
      toolCompleted(4, "call_9", false, "no file"),
      failure(5, "model unavailable"),
      changed(6, "running", "failed"),
      runCompleted(7),
    ]);

    expect(state.items.slice(2)).toEqual([
      {
        ...KB_SEARCH_OK,
        toolCallId: "call_9",
        tool: "read_file",
        status: "failed",
        summary: "no file",
      },
      { kind: "error", seq: 5, message: "model unavailable" },
      { kind: "state", seq: 6, state: "failed" },
    ]);
    expect(state.done).toBe(true);
  });

  it("updates the existing row when a tool call is re-run", () => {
    const state = applyAll([
      changed(1, null, "running"),
      toolStarted(2, "call_1"),
      toolCompleted(3, "call_1", false, "timed out"),
      toolStarted(4, "call_1"),
    ]);

    expect(state.items).toEqual([
      { kind: "state", seq: 1, state: "running" },
      { ...KB_SEARCH_OK, seq: 2, status: "running", summary: undefined },
    ]);
    const finished = applyEvent(state, toolCompleted(5, "call_1", true, "2 hits"));
    expect(finished.items).toEqual([
      { kind: "state", seq: 1, state: "running" },
      { ...KB_SEARCH_OK, seq: 2, summary: "2 hits" },
    ]);
  });
});

describe("applyEvent ordering and purity", () => {
  it("ignores an event whose seq is not after lastSeq", () => {
    const state = applyAll(SCRIPTED_RUN.slice(0, 6));

    expect(applyEvent(state, SCRIPTED_RUN[5] as RunEvent)).toBe(state);
    expect(applyEvent(state, delta(4, ANSWER_STEP, "again"))).toBe(state);
    expect(applyEvent(state, changed(1, null, "queued"))).toBe(state);
  });

  it("rebuilds the same timeline when a reconnect replays events already seen", () => {
    const once = applyAll(SCRIPTED_RUN);
    const replayed = applyAll(SCRIPTED_RUN, applyAll(SCRIPTED_RUN.slice(0, 6)));

    expect(replayed).toEqual(once);
    expect(answerText(replayed)).toBe(ANSWER);
  });

  it("never mutates the state or the event it is given", () => {
    let state = initialTimeline;
    for (const event of SCRIPTED_RUN) {
      const before = structuredClone(state);
      const frozenEvent = deepFreeze(structuredClone(event));
      const next = applyEvent(deepFreeze(state), frozenEvent);

      expect(state).toEqual(before);
      expect(next).not.toBe(state);
      state = next;
    }
    expect(initialTimeline).toEqual(EMPTY);
  });
});

describe("step.discarded", () => {
  const WITH_FAILED_ATTEMPT: RunEvent[] = [
    changed(1, null, "queued"),
    changed(2, "queued", "running"),
    delta(3, MODEL_STEP_1, "Let me "),
    discarded(4, MODEL_STEP_1),
    toolStarted(5, "call_1"),
    toolCompleted(6, "call_1", true, "3 hits"),
    delta(7, FAILED_STEP, "Your lease ren"),
    discarded(8, FAILED_STEP),
    delta(9, ANSWER_STEP, "Your lease renews on 1 March, "),
  ];

  it("removes that step's text, keeping the other steps in order", () => {
    const state = applyAll(WITH_FAILED_ATTEMPT);

    expect(state.segments).toEqual([
      { stepId: ANSWER_STEP, text: "Your lease renews on 1 March, " },
    ]);
    expect(answerText(state)).toBe("Your lease renews on 1 March, ");
    expect(state.items.filter((item) => item.kind === "tool")).toHaveLength(1);
  });

  it("leaves a run with a failed attempt showing its answer once", () => {
    const state = applyAll([
      ...WITH_FAILED_ATTEMPT,
      delta(10, ANSWER_STEP, "see leases.md."),
      completed(11, ANSWER, [LEASES]),
      changed(12, "running", "completed"),
      runCompleted(13),
    ]);

    expect(answerText(state)).toBe(ANSWER);
    expect(state.segments.map((segment) => segment.text).join("")).toBe(ANSWER);
    expect(state.citations).toEqual([LEASES]);
  });
});

describe("answerText", () => {
  it("prefers the completed message over the streamed segments", () => {
    const streamed = applyAll([
      changed(1, null, "running"),
      delta(2, ANSWER_STEP, "Your lease renews"),
    ]);
    const done = applyEvent(streamed, completed(3, "The stored answer cites leases.md."));

    expect(answerText(streamed)).toBe("Your lease renews");
    expect(answerText(done)).toBe("The stored answer cites leases.md.");
    expect(done.citations).toEqual([]);
    expect(answerText(applyEvent(streamed, completed(3, "")))).toBe(""); // set, though empty
  });

  it("joins the segments of several steps in arrival order", () => {
    const state = applyAll([
      delta(1, MODEL_STEP_1, "First. "),
      delta(2, ANSWER_STEP, "Second "),
      delta(3, MODEL_STEP_1, "again. "),
      delta(4, ANSWER_STEP, "part."),
    ]);

    expect(state.segments).toEqual([
      { stepId: MODEL_STEP_1, text: "First. again. " },
      { stepId: ANSWER_STEP, text: "Second part." },
    ]);
    expect(answerText(state)).toBe("First. again. Second part.");
  });
});
