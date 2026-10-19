import { render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { axeViolations } from "../../test/harness.tsx";
import { RunTimeline } from "./RunTimeline.tsx";
import { initialTimeline, type TimelineState } from "./timeline.ts";

const state: TimelineState = {
  ...initialTimeline,
  items: [
    { kind: "state", seq: 1, state: "running" },
    { kind: "tool", seq: 2, toolCallId: "a", tool: "kb.search", status: "running" },
    { kind: "tool", seq: 3, toolCallId: "b", tool: "read_file", status: "ok", summary: "found" },
    {
      kind: "tool",
      seq: 4,
      toolCallId: "c",
      tool: "missing",
      status: "failed",
      summary: "no file",
    },
    { kind: "error", seq: 5, message: "Model unavailable" },
  ],
  finalText: "Answer\nwith line breaks",
  citations: [{ file: "leases.md", snippet: "renewal" }],
};

it("renders every item kind, tool status, answer and sources with no axe violations", async () => {
  const { container } = render(<RunTimeline state={state} />);
  const rows = within(screen.getByRole("list", { name: "Run timeline" })).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual([
    "running",
    "kb.search running",
    "read_file ok — found",
    "missing failed — no file",
    "Model unavailable",
  ]);
  expect(screen.getByRole("region", { name: "Answer" })).toHaveTextContent(
    "Answer with line breaks",
  );
  expect(
    within(screen.getByRole("list", { name: "Sources" })).getByRole("listitem"),
  ).toHaveTextContent("leases.md");
  const canvas = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  expect(await axeViolations(container)).toEqual([]);
  canvas.mockRestore();
});

it("renders hostile markup as literal text without links, images or requests", () => {
  const request = vi.spyOn(globalThis, "fetch");
  const text =
    '[link](https://example.com) <a href="https://example.com">x</a> <img src="https://example.com/x.png">';
  render(<RunTimeline state={{ ...initialTimeline, finalText: text }} />);
  const answer = screen.getByRole("region", { name: "Answer" });
  expect(answer.textContent).toBe(text);
  expect(within(answer).queryByRole("link")).toBeNull();
  expect(within(answer).queryByRole("img")).toBeNull();
  expect(request).not.toHaveBeenCalled();
  request.mockRestore();
});

it("renders empty output and streamed text", () => {
  const { rerender } = render(<RunTimeline state={initialTimeline} />);
  expect(screen.getByRole("region", { name: "Answer" }).textContent).toBe("");
  expect(screen.getByRole("region", { name: "Answer" }).childElementCount).toBe(0);
  expect(
    within(screen.getByRole("list", { name: "Run timeline" })).queryByRole("listitem"),
  ).toBeNull();
  rerender(
    <RunTimeline state={{ ...initialTimeline, segments: [{ stepId: "s", text: "stream" }] }} />,
  );
  expect(screen.getByRole("region", { name: "Answer" })).toHaveTextContent("stream");
});

it("renders repeated identical citations as separate rows without key warnings", () => {
  const warn = vi.spyOn(console, "error").mockImplementation(() => undefined);
  const citation = { file: "leases.md", snippet: "renewal" };
  render(<RunTimeline state={{ ...initialTimeline, citations: [citation, citation] }} />);
  expect(
    within(screen.getByRole("list", { name: "Sources" })).getAllByRole("listitem"),
  ).toHaveLength(2);
  expect(warn).not.toHaveBeenCalled();
  warn.mockRestore();
});
