import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App.tsx";

function stubFetch(response: (request: Request) => Promise<Response>): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(response);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("App", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders the Threadhaven heading", () => {
    stubFetch(() => new Promise<Response>(() => {}));

    render(<App />);

    expect(screen.getByRole("heading", { level: 1, name: "Threadhaven" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Connecting to the API");
  });

  it("shows the API version from getHealth", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ status: "ok", version: "1.2.3" }));

    render(<App />);

    expect(await screen.findByText("API version 1.2.3")).toBeInTheDocument();
    const request = fetchMock.mock.calls[0]?.[0] as Request;
    expect(new URL(request.url).pathname).toBe("/api/v1/health");
  });

  it("shows the API as unavailable on an error response", async () => {
    stubFetch(async () => jsonResponse({ detail: "down" }, 503));

    render(<App />);

    expect(await screen.findByText("API unavailable")).toBeInTheDocument();
  });

  it("shows the API as unavailable when the request fails", async () => {
    stubFetch(() => Promise.reject(new TypeError("network down")));

    render(<App />);

    expect(await screen.findByText("API unavailable")).toBeInTheDocument();
  });

  it("aborts the request on unmount and ignores the abort error", async () => {
    const fetchMock = stubFetch(
      (request: Request) =>
        new Promise<Response>((_resolve, reject) => {
          request.signal.addEventListener("abort", () => reject(request.signal.reason));
        }),
    );

    const { unmount } = render(<App />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    unmount();

    const request = fetchMock.mock.calls[0]?.[0] as Request;
    expect(request.signal.aborted).toBe(true);
  });
});
