import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import axe from "axe-core";
import { vi } from "vitest";
import { createAppRouter } from "../router.tsx";

export type Handler = () => Response | Promise<Response>;

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

// Stubs fetch by "METHOD /path"; an unlisted request fails the test loudly.
export function stubApi(routes: Record<string, Handler>): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (request: Request) => {
    const key = `${request.method} ${new URL(request.url).pathname}`;
    const handler = routes[key];
    if (!handler) {
      throw new Error(`Unexpected request: ${key}`);
    }
    return handler();
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export const ME = { display_name: "Owner" };
export const SIGNED_IN: Record<string, Handler> = {
  "GET /api/v1/auth/status": () => json({ setup_required: false }),
  "GET /api/v1/auth/me": () => json(ME),
};
export const SIGNED_OUT: Record<string, Handler> = {
  "GET /api/v1/auth/status": () => json({ setup_required: false }),
  "GET /api/v1/auth/me": () => json({ detail: "Not authenticated" }, 401),
};
export const SETUP_REQUIRED: Record<string, Handler> = {
  "GET /api/v1/auth/status": () => json({ setup_required: true }),
};

export function renderApp(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router };
}

export async function axeViolations(container: Element): Promise<axe.Result[]> {
  const results = await axe.run(container, { rules: { region: { enabled: false } } });
  return results.violations;
}
