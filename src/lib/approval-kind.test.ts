import { describe, expect, it } from "vitest";
import { actionOnly } from "./approval-kind";

describe("actionOnly", () => {
  it("reads kind through to_jsonb, so it needs no kind column", () => {
    expect(actionOnly("ap")).toBe("coalesce(to_jsonb(ap)->>'kind', 'action') = 'action'");
  });

  it("names the table itself when the query has no alias", () => {
    expect(actionOnly()).toContain("to_jsonb(approvals)");
  });
});
