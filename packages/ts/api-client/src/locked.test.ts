// Locked test for P0-04: never edit, skip, weaken or delete (AGENTS.md).
import { describe, expect, expectTypeOf, it } from "vitest";
import { getHealth, type HealthResponse } from "./index.ts";

describe("generated api client", () => {
  it("types HealthResponse as status 'ok' and a string version", () => {
    expectTypeOf<HealthResponse>().toEqualTypeOf<{ status: "ok"; version: string }>();
    expectTypeOf<HealthResponse["status"]>().toEqualTypeOf<"ok">();
    expectTypeOf<HealthResponse["version"]>().toEqualTypeOf<string>();
  });

  it("exports getHealth as a function", () => {
    expect(getHealth).toBeTypeOf("function");
    expectTypeOf(getHealth).toBeFunction();
  });
});
