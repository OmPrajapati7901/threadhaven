import type { QueryClient } from "@tanstack/react-query";
import {
  createRootRouteWithContext,
  createRoute,
  createRouter,
  type ErrorComponentProps,
  Outlet,
  type RouterHistory,
  redirect,
} from "@tanstack/react-router";
import { authStatusQuery, meQuery } from "./api.ts";
import { Conversations } from "./routes/Conversations.tsx";
import { Login } from "./routes/Login.tsx";
import { Setup } from "./routes/Setup.tsx";

interface RouterContext {
  queryClient: QueryClient;
}

// Where an auth state sends the visitor: setup first, then login, then the app.
async function signedInOrRedirect(queryClient: QueryClient): Promise<void> {
  const status = await queryClient.fetchQuery(authStatusQuery);
  if (status.setup_required) {
    throw redirect({ to: "/setup" });
  }
  if ((await queryClient.fetchQuery(meQuery)) === null) {
    throw redirect({ to: "/login" });
  }
}

function RootLayout() {
  return (
    <main className="mx-auto max-w-3xl p-6">
      <Outlet />
    </main>
  );
}

function RootError({ error }: ErrorComponentProps) {
  return <p role="alert">{error instanceof Error ? error.message : "Something went wrong"}</p>;
}

const rootRoute = createRootRouteWithContext<RouterContext>()({
  component: RootLayout,
  errorComponent: RootError,
});

const setupRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/setup",
  beforeLoad: async ({ context }) => {
    const status = await context.queryClient.fetchQuery(authStatusQuery);
    if (!status.setup_required) {
      throw redirect({ to: "/" });
    }
  },
  component: Setup,
});

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  beforeLoad: async ({ context }) => {
    const status = await context.queryClient.fetchQuery(authStatusQuery);
    if (status.setup_required) {
      throw redirect({ to: "/setup" });
    }
    if ((await context.queryClient.fetchQuery(meQuery)) !== null) {
      throw redirect({ to: "/" });
    }
  },
  component: Login,
});

const conversationsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: ({ context }) => signedInOrRedirect(context.queryClient),
  component: Conversations,
});

// The chat view is built in P0-20; this keeps the "New conversation" target a real route.
const conversationRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/c/$id",
  beforeLoad: ({ context }) => signedInOrRedirect(context.queryClient),
  component: () => <h1 className="text-2xl font-semibold">Conversation</h1>,
});

const routeTree = rootRoute.addChildren([
  setupRoute,
  loginRoute,
  conversationsRoute,
  conversationRoute,
]);

export function createAppRouter(queryClient: QueryClient, history?: RouterHistory) {
  return createRouter({ routeTree, context: { queryClient }, history });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}
