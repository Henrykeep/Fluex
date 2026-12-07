import { describe, expect, it, vi } from "vitest";

import { createWorkspaceSettingsActions } from "@src/local-features/workspace/model/workspaceSettingsActions";

function buildSwitchActions(updateWorkspaceSettings) {
  const dispatch = vi.fn();
  const actions = createWorkspaceSettingsActions({
    state: {
      ui: {
        asrProvider: "aliyun_bailian",
        asrCloudModel: "paraformer-v2",
        asrBaseUrl: "https://dashscope.aliyuncs.com",
        asrApiKey: "draft-dashscope-key",
        hasAsrApiKey: true,
        asrApiKeyMasked: "****cope",
      },
    },
    dispatch,
    api: { updateWorkspaceSettings },
    coreApi: {},
  });
  return { actions, dispatch };
}

describe("Deepgram cloud ASR settings", () => {
  it("switches to Deepgram defaults without carrying Aliyun secrets", async () => {
    const updateWorkspaceSettings = vi.fn();
    const { actions } = buildSwitchActions(updateWorkspaceSettings);

    await actions.onChangeSetting("asrProvider", "deepgram");

    const submitted = updateWorkspaceSettings.mock.calls[0][0];
    expect(submitted.asrProvider).toBe("deepgram");
    expect(submitted.asrCloudModel).toBe("nova-3");
    expect(submitted.asrBaseUrl).toBe("https://api.deepgram.com");
    expect(submitted.asrApiKey).toBe("");
  });

  it("clears pending debounced saves before switching provider", async () => {
    vi.useFakeTimers();
    const updateWorkspaceSettings = vi.fn();
    const { actions } = buildSwitchActions(updateWorkspaceSettings);

    try {
      await actions.onChangeSetting("windowTokens", 500000);
      await actions.onChangeSetting("asrProvider", "deepgram");
      await vi.advanceTimersByTimeAsync(500);
    } finally {
      vi.useRealTimers();
    }

    expect(updateWorkspaceSettings).toHaveBeenCalledTimes(1);
    expect(updateWorkspaceSettings.mock.calls[0][0].asrProvider).toBe("deepgram");
  });

  it("tests Deepgram connection without persisting draft settings", async () => {
    const testAsrSettings = vi.fn(async () => ({ ok: true, message: "Deepgram ASR 连接正常。" }));
    const actions = createWorkspaceSettingsActions({
      state: { ui: { asrProvider: "deepgram", asrApiKey: "draft-key" } },
      dispatch: vi.fn(),
      api: { testAsrSettings },
      coreApi: {},
    });

    const result = await actions.onTestAsrConnection();

    expect(result).toEqual({ ok: true, message: "Deepgram ASR 连接正常。" });
    expect(testAsrSettings).toHaveBeenCalled();
  });
});
