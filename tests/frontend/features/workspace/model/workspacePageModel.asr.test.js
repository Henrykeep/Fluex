import { describe, expect, it, vi } from "vitest";

import { buildWorkspacePageModel } from "@workspace/workspace/ui/workspacePageModel";

describe("workspace page ASR actions", () => {
  it("maps the clear ASR key action into the settings panel actions", () => {
    const onClearAsrApiKey = vi.fn();

    const page = buildWorkspacePageModel({
      state: { ui: {} },
      selectedContextType: "library",
      onClearAsrApiKey,
    });

    expect(page.actions.clearAsrApiKey).toBe(onClearAsrApiKey);
  });
});
