import { describe, expect, it } from "vitest";
import { effectiveGate, raisedByFloor, type GatedTool } from "./gates";
import { TOOLS } from "./tools";

const low: GatedTool = { risk: "low" };
const medium: GatedTool = { risk: "medium" };
const high: GatedTool = { risk: "high" };
const implicitLow: GatedTool = { risk: "low", implicit: true };

describe("effectiveGate", () => {
  it("lets a low-risk tool the spec set to auto run on its own", () => {
    expect(effectiveGate(low, "auto", false)).toBe("auto");
  });

  it("keeps approval on a low-risk tool the spec gated", () => {
    expect(effectiveGate(low, "approval", false)).toBe("approval");
  });

  it("makes a low-risk tool the spec did not grant wait", () => {
    expect(effectiveGate(low, undefined, false)).toBe("approval");
  });

  it("makes a medium-risk tool wait even when the spec says auto (the floor)", () => {
    expect(effectiveGate(medium, "auto", false)).toBe("approval");
  });

  it("makes a high-risk tool wait even when the spec says auto (the floor)", () => {
    expect(effectiveGate(high, "auto", false)).toBe("approval");
  });

  it("keeps approval on a medium-risk tool the spec gated", () => {
    expect(effectiveGate(medium, "approval", false)).toBe("approval");
  });

  it("lets an implicit tool run on its own", () => {
    expect(effectiveGate(implicitLow, undefined, false)).toBe("auto");
  });

  it("lets a low-risk tool the runtime granted run on its own", () => {
    expect(effectiveGate(low, undefined, true)).toBe("auto");
  });

  it("applies the floor before any runtime grant", () => {
    expect(effectiveGate(medium, "auto", true)).toBe("approval");
    expect(effectiveGate({ risk: "high", implicit: true }, "auto", true)).toBe("approval");
  });

  it("leaves an unknown tool to the spec, defaulting to approval", () => {
    expect(effectiveGate(undefined, "auto", false)).toBe("auto");
    expect(effectiveGate(undefined, undefined, false)).toBe("approval");
  });
});

describe("raisedByFloor", () => {
  it("is true only when the spec said auto for a medium- or high-risk tool", () => {
    expect(raisedByFloor(medium, "auto")).toBe(true);
    expect(raisedByFloor(high, "auto")).toBe(true);
    expect(raisedByFloor(medium, "approval")).toBe(false);
    expect(raisedByFloor(medium, undefined)).toBe(false);
    expect(raisedByFloor(low, "auto")).toBe(false);
    expect(raisedByFloor(undefined, "auto")).toBe(false);
  });
});

describe("the real tool registry", () => {
  it("never lets a medium- or high-risk tool run unattended", () => {
    const risky = TOOLS.filter((t) => t.risk !== "low");
    expect(risky.length).toBeGreaterThan(0);
    for (const t of risky) {
      for (const runtimeGranted of [false, true]) {
        expect(effectiveGate(t, "auto", runtimeGranted), t.id).toBe("approval");
      }
    }
  });

  it("still rates the consequential actions as medium or high risk", () => {
    // These send, post, write or change something outside the workspace. If one is
    // ever rated "low", the floor stops protecting it: change that deliberately.
    const consequential = [
      "http_request",
      "send_email",
      "post_message",
      "post_teams_message",
      "s3_upload_file",
      "jira_create_issue",
      "github_create_issue",
      "kv_set",
      "sql_execute",
    ];
    for (const id of consequential) {
      const t = TOOLS.find((x) => x.id === id);
      expect(t, id).toBeDefined();
      expect(t!.risk, id).not.toBe("low");
    }
  });
});
