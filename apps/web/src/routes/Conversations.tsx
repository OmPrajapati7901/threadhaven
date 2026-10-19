import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { createConversation, logout } from "@threadhaven/api-client";
import { Button } from "@threadhaven/ui";
import { ApiError, apiOptions, conversationsQuery } from "../api.ts";

async function startConversation(): Promise<string> {
  const { data, response } = await createConversation({ ...apiOptions, body: {} });
  if (!data) {
    throw new ApiError("Could not start a conversation", response?.status ?? 0);
  }
  return data.id;
}

async function endSession(): Promise<void> {
  const { response } = await logout(apiOptions);
  if (!response?.ok) {
    throw new ApiError("Could not log out", response?.status ?? 0);
  }
}

export function Conversations() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const conversations = useQuery(conversationsQuery);
  const create = useMutation({
    mutationFn: startConversation,
    onSuccess: async (id) => {
      await queryClient.invalidateQueries({ queryKey: conversationsQuery.queryKey });
      await navigate({ to: "/c/$id", params: { id } });
    },
  });
  const signOut = useMutation({
    mutationFn: endSession,
    onSuccess: async () => {
      queryClient.clear();
      await navigate({ to: "/login" });
    },
  });
  const failure = create.error ?? signOut.error ?? conversations.error;

  return (
    <section className="grid gap-4">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">Conversations</h1>
        <div className="flex gap-2">
          <Button type="button" disabled={create.isPending} onClick={() => create.mutate()}>
            New conversation
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={signOut.isPending}
            onClick={() => signOut.mutate()}
          >
            Log out
          </Button>
        </div>
      </div>
      {failure && <p role="alert">{failure.message}</p>}
      {conversations.isPending && <p role="status">Loading conversations…</p>}
      {conversations.data?.length === 0 && <p>No conversations yet.</p>}
      {conversations.data && conversations.data.length > 0 && (
        <ul className="grid gap-2">
          {conversations.data.map((conversation) => (
            <li key={conversation.id}>
              <Link to="/c/$id" params={{ id: conversation.id }} className="underline">
                {conversation.title || "Untitled conversation"}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
