import { describe, expect, it } from "vitest";
import { parseRunEvent, type RunEventType } from "./index.ts";

const ENVELOPE = {
  v: 1,
  run_id: "019a0000-0000-7000-8000-000000000001",
  seq: 1,
  ts: "2026-10-18T12:00:00Z",
  step_id: null,
};
const MESSAGE_ID = "019a0000-0000-7000-8000-000000000002";

const SAMPLES: Record<RunEventType, Record<string, unknown>> = {
  "run.state_changed": { from_state: null, to_state: "queued", reason: null },
  "message.delta": { message_id: MESSAGE_ID, text: "Hel" },
  "message.completed": { message_id: MESSAGE_ID, text: "Hello", citations: [] },
  "tool.started": { tool_call_id: "c1", tool: "read_file", args_preview: { path: "a.txt" } },
  "tool.completed": { tool_call_id: "c1", ok: true, summary: "read 3 lines" },
  "usage.updated": { tokens_in: 10, tokens_out: 5, tokens_remaining: null },
  error: { category: "tool", message: "boom", retryable: false },
  "run.completed": { outcome: "completed" },
  "step.discarded": { reason: "provider_error" },
};

describe("parseRunEvent", () => {
  it.each(Object.entries(SAMPLES))("accepts a %s event", (type, fields) => {
    const event = parseRunEvent(JSON.stringify({ ...ENVELOPE, type, ...fields }));

    expect(event.type).toBe(type);
    expect(event.seq).toBe(1);
  });

  it("covers every event type of the union", () => {
    expect(Object.keys(SAMPLES)).toHaveLength(9);
  });

  it("throws on data that is not JSON", () => {
    expect(() => parseRunEvent("not json")).toThrow();
  });

  it.each([["null"], ["42"], ['"message.delta"'], ["[]"]])(
    "throws when the payload %s is not an object with a type",
    (data) => {
      expect(() => parseRunEvent(data)).toThrow(/Unknown run event type/);
    },
  );

  it("rejects a type named like an Object.prototype member", () => {
    expect(() => parseRunEvent(JSON.stringify({ type: "constructor" }))).toThrow();
  });
});
