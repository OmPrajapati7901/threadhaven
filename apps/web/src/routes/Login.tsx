import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { login } from "@threadhaven/api-client";
import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label } from "@threadhaven/ui";
import { type FormEvent, useState } from "react";
import { ApiError, apiOptions, meQuery } from "../api.ts";

const SECONDS_PER_MINUTE = 60;

function lockedMessage(retryAfter: string | null): string {
  const seconds = Number(retryAfter);
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "Locked, try again later";
  }
  const minutes = Math.ceil(seconds / SECONDS_PER_MINUTE);
  return `Locked, try again in ${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
}

async function logIn(password: string): Promise<void> {
  const { data, response } = await login({ ...apiOptions, body: { password } });
  if (data) {
    return;
  }
  const status = response?.status ?? 0;
  if (status === 401) {
    throw new ApiError("Wrong password", status);
  }
  if (status === 423) {
    throw new ApiError(lockedMessage(response?.headers.get("Retry-After") ?? null), status);
  }
  throw new ApiError("Could not log in", status);
}

export function Login() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [password, setPassword] = useState("");
  const signIn = useMutation({
    mutationFn: () => logIn(password),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: meQuery.queryKey });
      await navigate({ to: "/" });
    },
  });

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    signIn.mutate();
  }

  return (
    <Card className="mx-auto mt-16 w-full max-w-sm">
      <CardHeader>
        <CardTitle>
          <h1>Log in</h1>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-2">
            <Label htmlFor="password">Password</Label>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          {signIn.error && <p role="alert">{signIn.error.message}</p>}
          <Button type="submit" disabled={signIn.isPending}>
            Log in
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
