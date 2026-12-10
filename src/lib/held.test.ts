import { describe, expect, it } from "vitest";
import { answeredCalls } from "./held";

describe("answeredCalls", () => {
  const state = {
    messages: [
      { role: "user", content: "Go." },
      { role: "assistant", content: [{ type: "tool_use", id: "a" }] },
      { role: "user", content: [{ type: "tool_result", tool_use_id: "a", content: "ok" }] },
      { role: "assistant", content: [{ type: "tool_use", id: "b" }, { type: "tool_use", id: "c" }] },
    ],
    partial: [{ type: "tool_result", tool_use_id: "b", content: "ok" }],
  };

  it("counts an earlier turn's answered call, so its approval is not carried out again", () => {
    expect(answeredCalls(state).has("a")).toBe(true);
  });

  it("counts a call answered while the run waited", () => {
    expect(answeredCalls(state).has("b")).toBe(true);
  });

  it("leaves this turn's held call to be carried out", () => {
    expect(answeredCalls(state).has("c")).toBe(false);
  });

  it("reads an empty or missing state as nothing answered", () => {
    expect(answeredCalls({}).size).toBe(0);
    expect(answeredCalls(null).size).toBe(0);
  });
});
