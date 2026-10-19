import { act, renderHook } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initialTimeline } from "./timeline.ts";
import { useRunEvents } from "./useRunEvents.ts";

class FakeSource extends EventTarget {
  static instances: FakeSource[] = [];
  close = vi.fn();
  readonly url: string;
  constructor(url: string) {
    super();
    this.url = url;
    FakeSource.instances.push(this);
  }
  frame(type: string, data: unknown): void {
    this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data) }));
  }
}

const event = {
  run_id: "r",
  seq: 1,
  ts: "now",
  type: "run.state_changed",
  from_state: null,
  to_state: "running",
};

beforeEach(() => {
  FakeSource.instances = [];
  vi.stubGlobal("EventSource", FakeSource);
});
afterEach(() => vi.unstubAllGlobals());

it("subscribes to named events, ignores duplicates and closes on completion", () => {
  const { result, unmount } = renderHook(() => useRunEvents("r"));
  const source = FakeSource.instances[0] as FakeSource;
  expect(source.url).toBe("/api/v1/runs/r/events");
  act(() => source.frame(event.type, event));
  expect(result.current.runState).toBe("running");
  act(() => source.frame(event.type, event));
  expect(result.current.items).toHaveLength(1);
  act(() =>
    source.frame("run.completed", {
      ...event,
      seq: 2,
      type: "run.completed",
      outcome: "completed",
    }),
  );
  expect(result.current.done).toBe(true);
  expect(source.close).toHaveBeenCalledOnce();
  act(() => source.frame(event.type, { ...event, seq: 3 }));
  expect(result.current.lastSeq).toBe(2);
  unmount();
  expect(source.close).toHaveBeenCalledOnce();
});

it("skips rejected frames and leaves network reconnect to EventSource", () => {
  const { result } = renderHook(() => useRunEvents("r"));
  const source = FakeSource.instances[0] as FakeSource;
  act(() => {
    source.dispatchEvent(new MessageEvent("message.delta", { data: "bad JSON" }));
    source.frame("message.delta", { type: "new.type" });
    source.dispatchEvent(new Event("error"));
    source.frame("message", event);
  });
  expect(result.current).toEqual(initialTimeline);
  expect(source.close).not.toHaveBeenCalled();
  act(() => source.frame(event.type, event));
  expect(result.current.runState).toBe("running");
});

it("resets on replacement and null, closes on unmount and ignores old callbacks", () => {
  const { result, rerender, unmount } = renderHook(({ id }) => useRunEvents(id), {
    initialProps: { id: "r" as string | null },
  });
  const old = FakeSource.instances[0] as FakeSource;
  act(() => old.frame(event.type, event));
  rerender({ id: "next" });
  expect(old.close).toHaveBeenCalledOnce();
  expect(result.current).toEqual(initialTimeline);
  act(() => old.frame(event.type, { ...event, seq: 99 }));
  expect(result.current.lastSeq).toBe(0);
  rerender({ id: null });
  expect(FakeSource.instances[1]?.close).toHaveBeenCalledOnce();
  expect(FakeSource.instances).toHaveLength(2);
  unmount();
});

it("does not subscribe for a null run", () => {
  const { result } = renderHook(() => useRunEvents(null));
  expect(result.current).toEqual(initialTimeline);
  expect(FakeSource.instances).toHaveLength(0);
});

it("closes the active source on unmount before completion and ignores later frames", () => {
  const { result, unmount } = renderHook(() => useRunEvents("r"));
  const source = FakeSource.instances[0] as FakeSource;
  act(() => source.frame(event.type, event));
  unmount();
  expect(source.close).toHaveBeenCalledOnce();
  act(() => source.frame(event.type, { ...event, seq: 2 }));
  expect(result.current.lastSeq).toBe(1);
});

it("keeps one live source under StrictMode double mounting", () => {
  const { result } = renderHook(() => useRunEvents("r"), { wrapper: StrictMode });
  const live = FakeSource.instances.filter((source) => source.close.mock.calls.length === 0);
  expect(live).toHaveLength(1);
  for (const source of FakeSource.instances) {
    act(() => source.frame(event.type, event));
  }
  expect(result.current.items).toHaveLength(1);
});
