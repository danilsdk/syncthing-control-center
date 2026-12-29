import { describe, expect, it } from "vitest";
import { result } from "./bridge";

describe("A41 distribution responses", () => {
  const id = "a".repeat(32);
  const saved = { v: 1, id, action: "result", status: "saved" };
  it("only accepts a matching, complete result", () => {
    expect(result(saved, id)).toBe("saved");
    for (const change of [
      { v: true }, { v: 2 }, { id: "b".repeat(32) }, { id: undefined },
      { action: "save" }, { status: "selected" }, { status: "done" },
      { path: "hidden" }, { url: "https://example.invalid" },
    ]) expect(() => result({ ...saved, ...change }, id)).toThrow();
    expect(() => result(null, id)).toThrow();
  });
});
