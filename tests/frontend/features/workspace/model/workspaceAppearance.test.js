import { describe, expect, it } from "vitest";
import {
  DEFAULT_WORKSPACE_APPEARANCE,
  WORKSPACE_APPEARANCES,
  getWorkspaceAppearance,
  resolveWorkspaceDarkMode,
} from "@workspace/workspace/model/workspaceAppearance";

describe("workspace appearance presets", () => {
  it("provides five unique visual directions with Lumen as the original default", () => {
    expect(new Set(WORKSPACE_APPEARANCES.map((item) => item.id)).size).toBe(5);
    expect(DEFAULT_WORKSPACE_APPEARANCE).toBe("lumen");
    expect(getWorkspaceAppearance("unknown").id).toBe("lumen");
  });

  it("keeps fixed presets independent from the legacy light/dark setting", () => {
    expect(resolveWorkspaceDarkMode("openai", "light", false)).toBe(true);
    for (const id of ["ios", "claude", "notion"]) {
      expect(resolveWorkspaceDarkMode(id, "dark", true)).toBe(false);
    }
  });

  it("allows Lumen to follow the host and system preference", () => {
    expect(resolveWorkspaceDarkMode("lumen", "dark", false)).toBe(true);
    expect(resolveWorkspaceDarkMode("lumen", "system", true)).toBe(true);
    expect(resolveWorkspaceDarkMode("lumen", "light", true)).toBe(false);
  });
});
