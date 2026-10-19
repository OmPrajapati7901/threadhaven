import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import {
  getConversation,
  listMessages,
  type MessageOut,
  type RunState,
  type RunSummary,
  startRun,
} from "@threadhaven/api-client";
import { Button, Input, Label } from "@threadhaven/ui";
import { type FormEvent, useEffect, useState } from "react";
import { ApiError, apiOptions } from "../api.ts";
import { RunTimeline } from "../features/run/RunTimeline.tsx";
import { useRunEvents } from "../features/run/useRunEvents.ts";

const TERMINAL_STATES: readonly RunState[] = [
  "completed",
  "completed_with_warnings",
  "failed",
  "cancelled",
];

function isTerminal(state: RunState | null): boolean {
  return state !== null && TERMINAL_STATES.includes(state);
}

function isActive(run: RunSummary | null): run is RunSummary {
  return run !== null && !isTerminal(run.state);
}

async function fetchConversation(id: string) {
  const { data, response } = await getConversation({
    ...apiOptions,
    path: { conversation_id: id },
  });
  if (!data) {
    throw new ApiError("Could not load conversation", response?.status ?? 0);
  }
  return data;
}

async function fetchMessages(id: string) {
  const { data, response } = await listMessages({
    ...apiOptions,
    path: { conversation_id: id },
  });
  if (!data) {
    throw new ApiError("Could not load messages", response?.status ?? 0);
  }
  return data;
}

async function sendQuestion(id: string, message: string): Promise<string> {
  const { data, response } = await startRun({
    ...apiOptions,
    path: { conversation_id: id },
    body: { message },
  });
  if (!data) {
    throw new ApiError("Could not start run", response?.status ?? 0);
  }
  return data.run_id;
}

function announcement(state: RunState | null): string {
  return state === null ? "" : `Run ${state.replaceAll("_", " ")}`;
}

function ConversationHistory({ messages }: { messages: MessageOut[] }) {
  return (
    <ul aria-label="Conversation history" className="grid gap-2">
      {messages.map((message) => (
        <li key={message.id}>
          <strong>{message.role}</strong>
          <p className="whitespace-pre-wrap">{message.text}</p>
        </li>
      ))}
    </ul>
  );
}

type ComposerProps = { busy: boolean; onSend: (message: string) => Promise<void> };

function Composer({ busy, onSend }: ComposerProps) {
  const [question, setQuestion] = useState("");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || question.trim() === "") {
      return;
    }
    try {
      await onSend(question);
      setQuestion("");
    } catch {
      // The page shows the failure; the question stays so it can be sent again.
    }
  }

  return (
    <form className="grid gap-2" onSubmit={handleSubmit}>
      <Label htmlFor="message">Message</Label>
      <Input
        id="message"
        value={question}
        disabled={busy}
        onChange={(event) => setQuestion(event.target.value)}
      />
      <Button type="submit" disabled={busy}>
        Send
      </Button>
    </form>
  );
}

function ChatView({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const conversation = useQuery({
    queryKey: ["conversation", id],
    queryFn: () => fetchConversation(id),
  });
  const messages = useQuery({ queryKey: ["messages", id], queryFn: () => fetchMessages(id) });
  const [runId, setRunId] = useState<string | null>(null);
  const timeline = useRunEvents(runId);
  const latestRun = conversation.data?.latest_run ?? null;
  // Adopt a run that is still going when the page loads; later refetches never drop it.
  if (runId === null && isActive(latestRun)) {
    setRunId(latestRun.id);
  }
  const send = useMutation({
    mutationFn: (message: string) => sendQuestion(id, message),
    onSuccess: setRunId,
  });
  // A terminal state ends the run even if run.completed never arrives.
  const finished = timeline.done || isTerminal(timeline.runState);
  const busy = send.isPending || (runId !== null && !finished);

  useEffect(() => {
    if (finished) {
      void queryClient.invalidateQueries({ queryKey: ["messages", id] });
    }
  }, [finished, id, queryClient]);

  const failure = conversation.error ?? messages.error ?? send.error;
  return (
    <section className="grid gap-4">
      <h1 className="text-2xl font-semibold">{conversation.data?.title || "Conversation"}</h1>
      {failure && <p role="alert">{failure.message}</p>}
      <ConversationHistory messages={messages.data ?? []} />
      {runId !== null && <RunTimeline state={timeline} />}
      <p aria-live="polite" className="sr-only">
        {announcement(timeline.runState)}
      </p>
      <Composer busy={busy} onSend={async (message) => void (await send.mutateAsync(message))} />
    </section>
  );
}

export function Chat() {
  const { id } = useParams({ from: "/c/$id" });
  // Keyed by conversation so the selected run and the draft reset when the route param changes.
  return <ChatView key={id} id={id} />;
}
