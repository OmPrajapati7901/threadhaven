import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  axeViolations,
  json,
  renderApp,
  SETUP_REQUIRED,
  SIGNED_IN,
  SIGNED_OUT,
  stubApi,
} from "./test/harness.tsx";

afterEach(() => {
  vi.unstubAllGlobals();
});

const NEVER = () => new Promise<Response>(() => {});

async function submitPassword(password: string, field = "Password", button = "Log in") {
  await userEvent.type(screen.getByLabelText(field), password);
  await userEvent.click(screen.getByRole("button", { name: button }));
}

describe("setup", () => {
  it("is where a first visit lands, with labelled inputs and no a11y violations", async () => {
    stubApi(SETUP_REQUIRED);

    const { container, router } = renderApp("/");

    expect(await screen.findByRole("heading", { name: "Create your account" })).toBeVisible();
    expect(screen.getByLabelText("Display name")).toBeRequired();
    expect(screen.getByLabelText("Password")).toHaveAttribute("minlength", "12");
    expect(router.state.location.pathname).toBe("/setup");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("disables the button while pending", async () => {
    stubApi({ ...SETUP_REQUIRED, "POST /api/v1/auth/setup": NEVER });
    renderApp("/setup");
    await screen.findByRole("heading", { name: "Create your account" });
    await userEvent.type(screen.getByLabelText("Display name"), "Owner");

    await submitPassword("correct horse battery", "Password", "Create account");

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Create account" })).toBeDisabled(),
    );
  });

  it.each([
    [409, "Setup is already done"],
    [422, "Use a name and a password of at least 12 characters"],
    [500, "Could not create the account"],
  ])("shows the failure for a %i response", async (status, message) => {
    stubApi({
      ...SETUP_REQUIRED,
      "POST /api/v1/auth/setup": () => json({ detail: "x" }, status),
    });
    renderApp("/setup");
    await screen.findByRole("heading", { name: "Create your account" });
    await userEvent.type(screen.getByLabelText("Display name"), "Owner");

    await submitPassword("correct horse battery", "Password", "Create account");

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("goes to the list once setup is done", async () => {
    let signedUp = false;
    stubApi({
      "GET /api/v1/auth/status": () => json({ setup_required: !signedUp }),
      "GET /api/v1/auth/me": () => (signedUp ? json({ display_name: "Owner" }) : json({}, 401)),
      "POST /api/v1/auth/setup": () => {
        signedUp = true;
        return json({ display_name: "Owner" });
      },
      "GET /api/v1/conversations": () => json([]),
    });
    const { router } = renderApp("/setup");
    await screen.findByRole("heading", { name: "Create your account" });
    await userEvent.type(screen.getByLabelText("Display name"), "Owner");

    await submitPassword("correct horse battery", "Password", "Create account");

    expect(await screen.findByRole("heading", { name: "Conversations" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/");
  });

  it("redirects to the list when the owner already exists", async () => {
    stubApi({ ...SIGNED_IN, "GET /api/v1/conversations": () => json([]) });

    const { router } = renderApp("/setup");

    expect(await screen.findByRole("heading", { name: "Conversations" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/");
  });
});

describe("login", () => {
  it("is where a signed-out visit lands, with a labelled input and no a11y violations", async () => {
    stubApi(SIGNED_OUT);

    const { container, router } = renderApp("/");

    expect(await screen.findByRole("heading", { name: "Log in" })).toBeVisible();
    expect(screen.getByLabelText("Password")).toBeRequired();
    expect(router.state.location.pathname).toBe("/login");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("disables the button while pending", async () => {
    stubApi({ ...SIGNED_OUT, "POST /api/v1/auth/login": NEVER });
    renderApp("/login");
    await screen.findByRole("heading", { name: "Log in" });

    await submitPassword("secret");

    await waitFor(() => expect(screen.getByRole("button", { name: "Log in" })).toBeDisabled());
  });

  it("shows Wrong password on a 401", async () => {
    stubApi({
      ...SIGNED_OUT,
      "POST /api/v1/auth/login": () => json({ detail: "Wrong password" }, 401),
    });
    renderApp("/login");
    await screen.findByRole("heading", { name: "Log in" });

    await submitPassword("nope");

    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong password");
  });

  it.each([
    ["125", "Locked, try again in 3 minutes"],
    ["30", "Locked, try again in 1 minute"],
    [null, "Locked, try again later"],
  ])("shows the lock for Retry-After %s", async (retryAfter, message) => {
    const headers: Record<string, string> = retryAfter ? { "Retry-After": retryAfter } : {};
    stubApi({
      ...SIGNED_OUT,
      "POST /api/v1/auth/login": () => json({ detail: "Too many failed logins" }, 423, headers),
    });
    renderApp("/login");
    await screen.findByRole("heading", { name: "Log in" });

    await submitPassword("nope");

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("shows a generic failure for other responses", async () => {
    stubApi({ ...SIGNED_OUT, "POST /api/v1/auth/login": () => json({ detail: "x" }, 500) });
    renderApp("/login");
    await screen.findByRole("heading", { name: "Log in" });

    await submitPassword("nope");

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not log in");
  });

  it("opens the list after a successful login", async () => {
    let signedIn = false;
    stubApi({
      "GET /api/v1/auth/status": () => json({ setup_required: false }),
      "GET /api/v1/auth/me": () => (signedIn ? json({ display_name: "Owner" }) : json({}, 401)),
      "POST /api/v1/auth/login": () => {
        signedIn = true;
        return json({ display_name: "Owner" });
      },
      "GET /api/v1/conversations": () => json([]),
    });
    renderApp("/login");
    await screen.findByRole("heading", { name: "Log in" });

    await submitPassword("secret");

    expect(await screen.findByRole("heading", { name: "Conversations" })).toBeVisible();
  });

  it("sends a signed-in visitor to the list, and a first-run visitor to setup", async () => {
    stubApi({ ...SIGNED_IN, "GET /api/v1/conversations": () => json([]) });
    const signedIn = renderApp("/login");
    expect(await screen.findByRole("heading", { name: "Conversations" })).toBeVisible();
    signedIn.unmount();
    vi.unstubAllGlobals();

    stubApi(SETUP_REQUIRED);
    renderApp("/login");
    expect(await screen.findByRole("heading", { name: "Create your account" })).toBeVisible();
  });
});

describe("api failures", () => {
  it("shows an alert when the API cannot be reached", async () => {
    stubApi({ "GET /api/v1/auth/status": () => json({}, 503) });

    renderApp("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the API");
  });

  it("shows an alert when the session check fails", async () => {
    stubApi({ ...SIGNED_OUT, "GET /api/v1/auth/me": () => json({}, 500) });

    renderApp("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the API");
  });
});
