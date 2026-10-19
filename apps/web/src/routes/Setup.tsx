import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { setup } from "@threadhaven/api-client";
import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label } from "@threadhaven/ui";
import { type FormEvent, useState } from "react";
import { ApiError, apiOptions, meQuery } from "../api.ts";

export const MIN_PASSWORD_LENGTH = 12;

async function createOwner(displayName: string, password: string): Promise<void> {
  const { data, response } = await setup({
    ...apiOptions,
    body: { display_name: displayName, password },
  });
  if (data) {
    return;
  }
  const status = response?.status ?? 0;
  if (status === 409) {
    throw new ApiError("Setup is already done", status);
  }
  if (status === 422) {
    throw new ApiError(
      `Use a name and a password of at least ${MIN_PASSWORD_LENGTH} characters`,
      status,
    );
  }
  throw new ApiError("Could not create the account", status);
}

export function Setup() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const create = useMutation({
    mutationFn: () => createOwner(displayName, password),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: meQuery.queryKey });
      await navigate({ to: "/" });
    },
  });

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <Card className="mx-auto mt-16 w-full max-w-sm">
      <CardHeader>
        <CardTitle>
          <h1>Create your account</h1>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-2">
            <Label htmlFor="display-name">Display name</Label>
            <Input
              id="display-name"
              autoComplete="name"
              required
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor="password">Password</Label>
            <Input
              id="password"
              type="password"
              autoComplete="new-password"
              minLength={MIN_PASSWORD_LENGTH}
              required
              aria-describedby="password-hint"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <p id="password-hint" className="text-sm text-muted-foreground">
              At least {MIN_PASSWORD_LENGTH} characters.
            </p>
          </div>
          {create.error && <p role="alert">{create.error.message}</p>}
          <Button type="submit" disabled={create.isPending}>
            Create account
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
