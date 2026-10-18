import { getHealth } from "@threadhaven/api-client";
import { useEffect, useState } from "react";

type VersionState =
  | { kind: "loading" }
  | { kind: "ready"; version: string }
  | { kind: "unavailable" };

function versionText(state: VersionState): string {
  switch (state.kind) {
    case "loading":
      return "Connecting to the API…";
    case "ready":
      return `API version ${state.version}`;
    case "unavailable":
      return "API unavailable";
  }
}

export default function App() {
  const [state, setState] = useState<VersionState>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    // Same origin as the page: Vite proxies /api in dev, and absolute URLs work in every runtime.
    getHealth({ baseUrl: window.location.origin, signal: controller.signal })
      .then(({ data }) => {
        setState(data ? { kind: "ready", version: data.version } : { kind: "unavailable" });
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setState({ kind: "unavailable" });
        }
      });
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>Threadhaven</h1>
      <p role="status">{versionText(state)}</p>
    </main>
  );
}
