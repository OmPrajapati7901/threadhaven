import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { axeViolations, json, renderApp, SIGNED_IN, stubApi } from "./test/harness.tsx";

afterEach(() => {
  vi.unstubAllGlobals();
});

const ROWS = [
  { id: "c2", title: "Second", created_at: "2026-10-18T10:00:00Z" },
  { id: "c1", title: "", created_at: "2026-10-18T09:00:00Z" },
];

describe("conversation list", () => {
  it("shows the rows newest first as links, with no a11y violations", async () => {
    stubApi({ ...SIGNED_IN, "GET /api/v1/conversations": () => json(ROWS) });

    const { container } = renderApp("/");

    const items = within(await screen.findByRole("list")).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["Second", "Untitled conversation"]);
    expect(within(items[0] as HTMLElement).getByRole("link")).toHaveAttribute("href", "/c/c2");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("says so when there are no conversations", async () => {
    stubApi({ ...SIGNED_IN, "GET /api/v1/conversations": () => json([]) });

    renderApp("/");

    expect(await screen.findByText("No conversations yet.")).toBeVisible();
    expect(screen.queryByRole("listitem")).toBeNull();
  });

  it("shows an alert when the list cannot be loaded", async () => {
    stubApi({ ...SIGNED_IN, "GET /api/v1/conversations": () => json({}, 500) });

    renderApp("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load conversations");
  });

  it("creates a conversation and opens it", async () => {
    stubApi({
      ...SIGNED_IN,
      "GET /api/v1/conversations": () => json([]),
      "POST /api/v1/conversations": () => json({ id: "new1", title: "", created_at: "now" }, 201),
    });
    const { router } = renderApp("/");

    await userEvent.click(await screen.findByRole("button", { name: "New conversation" }));

    await waitFor(() => expect(router.state.location.pathname).toBe("/c/new1"));
    expect(await screen.findByRole("heading", { name: "Conversation" })).toBeVisible();
  });

  it("shows an alert when creating fails", async () => {
    stubApi({
      ...SIGNED_IN,
      "GET /api/v1/conversations": () => json([]),
      "POST /api/v1/conversations": () => json({ detail: "x" }, 500),
    });
    renderApp("/");

    await userEvent.click(await screen.findByRole("button", { name: "New conversation" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not start a conversation");
  });

  it("logs out to the login page", async () => {
    let signedIn = true;
    stubApi({
      "GET /api/v1/auth/status": () => json({ setup_required: false }),
      "GET /api/v1/auth/me": () => (signedIn ? json({ display_name: "Owner" }) : json({}, 401)),
      "GET /api/v1/conversations": () => json([]),
      "POST /api/v1/auth/logout": () => {
        signedIn = false;
        return new Response(null, { status: 204 });
      },
    });
    const { router } = renderApp("/");

    await userEvent.click(await screen.findByRole("button", { name: "Log out" }));

    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  });

  it("shows an alert when logout fails", async () => {
    stubApi({
      ...SIGNED_IN,
      "GET /api/v1/conversations": () => json([]),
      "POST /api/v1/auth/logout": () => new Response(null, { status: 500 }),
    });
    renderApp("/");

    await userEvent.click(await screen.findByRole("button", { name: "Log out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not log out");
  });
});
