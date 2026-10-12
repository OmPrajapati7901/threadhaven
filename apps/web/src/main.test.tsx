import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// main.tsx mounts the app as a side effect of being imported, so every test imports a fresh copy.
async function importEntry(): Promise<void> {
  await act(async () => {
    await import("./main.tsx");
  });
}

describe("main entry", () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    document.body.replaceChildren();
  });

  it("mounts the app into #root", async () => {
    const root = document.createElement("div");
    root.id = "root";
    document.body.append(root);

    await importEntry();

    expect(screen.getByRole("heading", { level: 1, name: "Threadhaven" })).toBeInTheDocument();
  });

  it("throws a clear error when #root is missing", async () => {
    await expect(importEntry()).rejects.toThrow("index.html is missing the #root element");
  });
});
