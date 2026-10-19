import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { axeViolations, json, renderApp, SIGNED_IN, stubApi } from "./test/harness.tsx";

class FakeSource extends EventTarget {
  static instances: FakeSource[] = [];
  close = vi.fn();
  readonly url: string;
  constructor(url: string) {
    super();
    this.url = url;
    FakeSource.instances.push(this);
  }
  frame(type: string, fields: Record<string, unknown> = {}): void {
    this.dispatchEvent(
      new MessageEvent(type, { data: JSON.stringify({ type, run_id: "r", ts: "now", ...fields }) }),
    );
  }
}
const detail = { id: "c", title: "", created_at: "now", latest_run: null };
const message = {
  id: "m",
  role: "user",
  text: "Earlier\nmessage",
  seq: 1,
  run_id: null,
  created_at: "now",
};
function routes(state: string | null = null) {
  return {
    ...SIGNED_IN,
    "GET /api/v1/conversations/c": () =>
      json({
        ...detail,
        latest_run: state ? { id: "r", state, conversation_id: "c", created_at: "now" } : null,
      }),
    "GET /api/v1/conversations/c/messages": () => json([message]),
  };
}
beforeEach(() => {
  FakeSource.instances = [];
  vi.stubGlobal("EventSource", FakeSource);
});
afterEach(() => vi.unstubAllGlobals());

it("loads history, subscribes to an active latest run, and announces completion without tokens", async () => {
  const messages = vi.fn(() => json([message]));
  stubApi({ ...routes("running"), "GET /api/v1/conversations/c/messages": messages });
  const { container } = renderApp("/c/c");
  expect(await screen.findByLabelText("Message")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  expect(await screen.findByText(/Earlier/)).toBeVisible();
  await waitFor(() => expect(FakeSource.instances[0]?.url).toBe("/api/v1/runs/r/events"));
  const source = FakeSource.instances[0] as FakeSource;
  act(() => {
    source.frame("message.delta", { seq: 1, message_id: "s", text: "secret tokens" });
    source.frame("run.state_changed", { seq: 2, from_state: "running", to_state: "completed" });
    source.frame("run.completed", { seq: 3, outcome: "completed" });
  });
  await waitFor(() => expect(messages).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Message")).toBeEnabled();
  expect(container.querySelectorAll('[aria-live="polite"]')).toHaveLength(1);
  expect(container.querySelector('[aria-live="polite"]')).toHaveTextContent("Run completed");
  expect(container.querySelector('[aria-live="polite"]')).not.toHaveTextContent("secret tokens");
  const canvas = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  expect(await axeViolations(container)).toEqual([]);
  canvas.mockRestore();
});

it.each([null, "completed", "completed_with_warnings", "failed", "cancelled"])(
  "does not subscribe to a terminal or absent latest run: %s",
  async (state) => {
    stubApi(routes(state));
    renderApp("/c/c");
    expect(await screen.findByLabelText("Message")).toBeEnabled();
    expect(FakeSource.instances).toHaveLength(0);
  },
);

it("sends the question, disables while pending, and subscribes to the returned run", async () => {
  let finish: ((response: Response) => void) | undefined;
  const fetchMock = stubApi({
    ...routes(),
    "POST /api/v1/conversations/c/runs": () =>
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
  });
  renderApp("/c/c");
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Message"), "Question?");
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect(screen.getByLabelText("Message")).toBeDisabled();
  const request = fetchMock.mock.calls
    .map(([request]) => request)
    .find((request) => request.method === "POST");
  expect(await request?.json()).toEqual({ message: "Question?" });
  await act(async () => finish?.(json({ run_id: "new-run", events_url: "/unused" }, 202)));
  await waitFor(() => expect(FakeSource.instances[0]?.url).toBe("/api/v1/runs/new-run/events"));
  expect(screen.getByLabelText("Message")).toHaveValue("");
});

it("preserves the question and displays a failed submission", async () => {
  stubApi({ ...routes(), "POST /api/v1/conversations/c/runs": () => json({}, 503) });
  renderApp("/c/c");
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Message"), "Keep this");
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not start run");
  expect(screen.getByLabelText("Message")).toHaveValue("Keep this");
  expect(screen.getByLabelText("Message")).toBeEnabled();
});

it.each(["conversation", "messages"])("shows %s load errors", async (failure) => {
  stubApi({
    ...routes(),
    [`GET /api/v1/conversations/c${failure === "messages" ? "/messages" : ""}`]: () =>
      json({}, 500),
  });
  renderApp("/c/c");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    failure === "messages" ? "Could not load messages" : "Could not load conversation",
  );
});

it("resets the selected run and question when changing conversation", async () => {
  stubApi({
    ...routes("running"),
    "GET /api/v1/conversations/d": () => json({ ...detail, id: "d" }),
    "GET /api/v1/conversations/d/messages": () => json([]),
  });
  const { router } = renderApp("/c/c");
  expect(await screen.findByLabelText("Message")).toBeDisabled();
  await act(async () => {
    await router.navigate({ to: "/c/$id", params: { id: "d" } });
  });
  expect(await screen.findByLabelText("Message")).toBeEnabled();
  expect(FakeSource.instances[0]?.close).toHaveBeenCalledOnce();
});

it("re-enables the input when the run reaches a terminal state without run.completed", async () => {
  stubApi(routes("running"));
  renderApp("/c/c");
  expect(await screen.findByLabelText("Message")).toBeDisabled();
  await waitFor(() => expect(FakeSource.instances).toHaveLength(1));
  const source = FakeSource.instances[0] as FakeSource;
  act(() =>
    source.frame("run.state_changed", {
      seq: 1,
      from_state: "running",
      to_state: "completed_with_warnings",
    }),
  );
  await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
  expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent(
    "Run completed with warnings",
  );
});
