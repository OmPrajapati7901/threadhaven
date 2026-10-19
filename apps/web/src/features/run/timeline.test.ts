import type { RunEvent } from "@threadhaven/api-client";
import { expect, it } from "vitest";
import { answerText, applyEvent, initialTimeline } from "./timeline.ts";

const envelope = { run_id: "r", seq: 1, ts: "now" };

it("uses message_id when a delta has no step_id", () => {
  const event: RunEvent = { ...envelope, type: "message.delta", message_id: "m", text: "hello" };
  const state = applyEvent(initialTimeline, event);
  expect(state.segments).toEqual([{ stepId: "m", text: "hello" }]);
  expect(answerText(state)).toBe("hello");
});

it("advances only lastSeq for a completion without a tool row", () => {
  const event: RunEvent = {
    ...envelope,
    type: "tool.completed",
    tool_call_id: "unknown",
    ok: false,
    summary: "no row",
  };
  expect(applyEvent(initialTimeline, event)).toEqual({ ...initialTimeline, lastSeq: 1 });
});

it("keeps other segments when discarding an unknown step", () => {
  const state = { ...initialTimeline, segments: [{ stepId: "keep", text: "safe" }] };
  const event: RunEvent = {
    ...envelope,
    type: "step.discarded",
    step_id: "missing",
    reason: "interrupted",
  };
  expect(applyEvent(state, event).segments).toEqual(state.segments);
});
