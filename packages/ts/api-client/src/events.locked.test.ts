// Locked test for P0-15: never edit, skip, weaken or delete (AGENTS.md).
import { describe, expect, expectTypeOf, it } from "vitest";
import { parseRunEvent, type RunEvent } from "./index.ts";

describe("run events in the generated client", () => {
  it("narrows on type 'message.delta' to expose text", () => {
    const event = {} as RunEvent;
    if (event.type === "message.delta") {
      expectTypeOf(event.text).toEqualTypeOf<string>();
    }
  });

  it("rejects an unknown event type", () => {
    expect(() => parseRunEvent(JSON.stringify({ type: "no.such.event" }))).toThrow();
  });
});
