import { queryOptions } from "@tanstack/react-query";
import {
  type AuthStatus,
  type ConversationSummary,
  getAuthStatus,
  getMe,
  listConversations,
  type Me,
} from "@threadhaven/api-client";

// The generated client does not export its instance, so every call spreads these options.
// Same origin as the page: Vite proxies /api in dev, and an absolute URL works in every runtime.
// `credentials: "include"` sends the HttpOnly session cookie.
export const apiOptions = {
  baseUrl: window.location.origin,
  credentials: "include",
} as const;

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

// Always fetch fresh: the route guards decide where the user goes from this answer.
const ALWAYS_REFETCH = 0;

export const authStatusQuery = queryOptions({
  queryKey: ["auth", "status"],
  staleTime: ALWAYS_REFETCH,
  queryFn: async (): Promise<AuthStatus> => {
    const { data, response } = await getAuthStatus(apiOptions);
    if (!data) {
      throw new ApiError("Could not reach the API", response?.status ?? 0);
    }
    return data;
  },
});

// null means signed out: a 401 is an answer here, not a failure.
export const meQuery = queryOptions({
  queryKey: ["auth", "me"],
  staleTime: ALWAYS_REFETCH,
  queryFn: async (): Promise<Me | null> => {
    const { data, response } = await getMe(apiOptions);
    if (data) {
      return data;
    }
    if (response?.status === 401) {
      return null;
    }
    throw new ApiError("Could not reach the API", response?.status ?? 0);
  },
});

export const conversationsQuery = queryOptions({
  queryKey: ["conversations"],
  queryFn: async (): Promise<ConversationSummary[]> => {
    const { data, response } = await listConversations(apiOptions);
    if (!data) {
      throw new ApiError("Could not load conversations", response?.status ?? 0);
    }
    return data;
  },
});
