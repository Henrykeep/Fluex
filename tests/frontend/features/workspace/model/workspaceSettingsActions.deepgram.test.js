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

  it("marks a cleared ASR key as edited so the API can delete it", async () => {
    const dispatch = vi.fn();
    const actions = createWorkspaceSettingsActions({
      state: {
        ui: {
          asrProvider: "deepgram",
          asrApiKey: "saved-key",
          asrApiKeyDirty: false,
          asrApiKeyMasked: "cf32****db75",
          hasAsrApiKey: true,
        },
      },
      dispatch,
      api: {},
      coreApi: {},
    });

    await actions.onChangeSetting("asrApiKey", "");

    const loaded = dispatch.mock.calls
      .map(([action]) => action)
      .find((action) => action.type === "workspace_settings_loaded");
    expect(loaded.settings.asrApiKey).toBe("");
    expect(loaded.settings.asrApiKeyDirty).toBe(true);
  });

  it("preserves the edit flag while saving and clears it after success", async () => {
    const dispatch = vi.fn();
    const updateWorkspaceSettings = vi.fn(async (settings) => ({
      ...settings,
      hasAsrApiKey: true,
      asrApiKeyMasked: "cf32****db75",
    }));
    const actions = createWorkspaceSettingsActions({
      state: {
        ui: {
          asrProvider: "deepgram",
          asrBaseUrl: "https://api.deepgram.com",
          asrApiKey: "",
          asrApiKeyDirty: true,
          asrApiKeyMasked: "cf32****db75",
          hasAsrApiKey: true,
        },
      },
      dispatch,
      api: { updateWorkspaceSettings },
      coreApi: {},
    });

    await actions.onSaveAsrSettings();

    expect(updateWorkspaceSettings.mock.calls[0][0].asrApiKeyDirty).toBe(true);
    const loaded = dispatch.mock.calls
      .map(([action]) => action)
      .findLast((action) => action.type === "workspace_settings_loaded");
    expect(loaded.settings.asrApiKeyDirty).toBe(false);
  });

  it("clears a saved ASR key through an explicit empty value", async () => {
    const dispatch = vi.fn();
    const updateWorkspaceSettings = vi.fn(async (settings) => ({
      ...settings,
      hasAsrApiKey: false,
      asrApiKeyMasked: "",
    }));
    const actions = createWorkspaceSettingsActions({
      state: {
        ui: {
          asrProvider: "deepgram",
          asrBaseUrl: "https://api.deepgram.com",
          asrApiKey: "",
          asrApiKeyDirty: false,
          asrApiKeyMasked: "cf32****db75",
          hasAsrApiKey: true,
        },
      },
      dispatch,
      api: { updateWorkspaceSettings },
      coreApi: {},
    });

    await actions.onClearAsrApiKey();

    const submitted = updateWorkspaceSettings.mock.calls[0][0];
    expect(submitted.asrApiKey).toBe("");
    expect(submitted.asrApiKeyDirty).toBe(true);
    const loaded = dispatch.mock.calls
      .map(([action]) => action)
      .findLast((action) => action.type === "workspace_settings_loaded");
    expect(loaded.settings.hasAsrApiKey).toBe(false);
    expect(loaded.settings.asrApiKeyDirty).toBe(false);
  });
});
