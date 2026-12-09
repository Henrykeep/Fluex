import { describe, expect, it, vi } from "vitest";

import {
  createWorkspaceSettingsActions,
  validateEmbeddingSettings,
} from "@src/local-features/workspace/model/workspaceSettingsActions";
import { buildWorkspacePageModel } from "@workspace/workspace/ui/workspacePageModel";

function buildActions(ui, api = {}) {
  const dispatch = vi.fn();
  const state = { ui };
  const actions = createWorkspaceSettingsActions({
    state,
    dispatch,
    api,
    coreApi: {},
  });
  return { actions, dispatch, state };
}

describe("cloud embedding settings", () => {
  it("maps the real settings panel handlers through the workspace page model", () => {
    const page = buildWorkspacePageModel({
      state: { library: { series: [] } },
      ui: {},
      selectedContextType: "library",
      onSaveEmbeddingSettings: () => "saved",
      onTestEmbeddingConnection: () => "tested",
    });

    expect(page.actions.saveEmbeddingSettings).toBeTypeOf("function");
    expect(page.actions.testEmbeddingConnection).toBeTypeOf("function");
  });

  it("switching to cloud clears the local embedding profile without saving incomplete settings", async () => {
    const updateWorkspaceSettings = vi.fn();
    const { actions, dispatch, state } = buildActions({
      ragEmbeddingProvider: "fastembed",
      ragEmbeddingModel: "BAAI/bge-small-zh-v1.5",
      ragEmbeddingEndpoint: "https://old.example/v1/embeddings",
      ragEmbeddingDimensions: 512,
      ragEmbeddingApiKey: "draft-key",
      hasRagEmbeddingApiKey: true,
      ragEmbeddingApiKeyMasked: "****key",
      windowTokens: 500000,
    }, { updateWorkspaceSettings });

    await actions.onChangeSetting("ragEmbeddingProvider", "openai_compatible");

    expect(updateWorkspaceSettings).not.toHaveBeenCalled();
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      type: "workspace_settings_loaded",
      settings: expect.objectContaining({
        hasRagEmbeddingApiKey: true,
        ragEmbeddingApiKeyMasked: "****key",
      }),
    }));
    expect(actions.onChangeSetting).toBeDefined();
  });

  it("switching back to local saves the compatible profile and clears pending debounce", async () => {
    vi.useFakeTimers();
    const updateWorkspaceSettings = vi.fn(async (settings) => settings);
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "",
      ragEmbeddingEndpoint: "",
      ragEmbeddingDimensions: null,
      ragEmbeddingApiKey: "",
      hasRagEmbeddingApiKey: false,
      ragEmbeddingApiKeyMasked: "",
      ragMaxHits: 5,
      windowTokens: 500000,
    }, { updateWorkspaceSettings });

    try {
      await actions.onChangeSetting("windowTokens", 600000);
      await actions.onChangeSetting("ragEmbeddingProvider", "fastembed");
      await vi.advanceTimersByTimeAsync(500);
    } finally {
      vi.useRealTimers();
    }

    expect(updateWorkspaceSettings).toHaveBeenCalledTimes(1);
    expect(updateWorkspaceSettings.mock.calls[0][0].ragEmbeddingProvider).toBe("fastembed");
    expect(updateWorkspaceSettings.mock.calls[0][0].ragEmbeddingModel).toBe("BAAI/bge-small-zh-v1.5");
  });

  it("validates cloud fields before save and does not submit partial values", async () => {
    const updateWorkspaceSettings = vi.fn();
    const testEmbeddingSettings = vi.fn();
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, testEmbeddingSettings });

    await actions.onSaveEmbeddingSettings();
    const testResult = await actions.onTestEmbeddingConnection();

    expect(updateWorkspaceSettings).not.toHaveBeenCalled();
    expect(testEmbeddingSettings).not.toHaveBeenCalled();
    expect(testResult.ok).toBe(false);
    expect(testResult.message).toBe("Embedding 模型名称不能为空。");
  });

  it("tests the cloud draft without persisting it", async () => {
    const updateWorkspaceSettings = vi.fn();
    const testEmbeddingSettings = vi.fn(async () => ({ ok: true, message: "云端 Embedding 连接正常。" }));
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, testEmbeddingSettings });

    const result = await actions.onTestEmbeddingConnection();

    expect(result).toEqual({ ok: true, message: "云端 Embedding 连接正常。" });
    expect(testEmbeddingSettings.mock.calls[0][0].ragEmbeddingApiKey).toBe("draft-key");
    expect(updateWorkspaceSettings).not.toHaveBeenCalled();
  });

  it("discovers embedding models with the draft endpoint and key", async () => {
    const discoverEmbeddingModels = vi.fn(async () => [
      { id: "BAAI/bge-m3", defaultDimensions: 1024, supportedDimensions: [1024] },
    ]);
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "",
      ragEmbeddingEndpoint: "https://emrank.tech/v1",
      ragEmbeddingDimensions: null,
      ragEmbeddingApiKey: "draft-key",
      hasRagEmbeddingApiKey: false,
    }, { discoverEmbeddingModels });

    const models = await actions.onDiscoverEmbeddingModels();

    expect(models).toEqual([
      { id: "BAAI/bge-m3", defaultDimensions: 1024, supportedDimensions: [1024] },
    ]);
    expect(discoverEmbeddingModels).toHaveBeenCalledTimes(1);
    expect(discoverEmbeddingModels.mock.calls[0][0]).toMatchObject({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingEndpoint: "https://emrank.tech/v1",
      ragEmbeddingApiKey: "draft-key",
    });
  });

  it("uses the same validation for saved and draft keys", () => {
    const settings = {
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "",
      hasRagEmbeddingApiKey: true,
    };
    expect(validateEmbeddingSettings(settings)).toBe("");
    settings.hasRagEmbeddingApiKey = false;
    expect(validateEmbeddingSettings(settings)).toBe("请先填写 Embedding API Key。");
  });

  it("refreshes the RAG model list after saving cloud settings succeeds", async () => {
    const updateWorkspaceSettings = vi.fn(async (settings) => settings);
    const loadRagModels = vi.fn(async () => [{ key: "reranker", downloaded: true }]);
    const { actions, dispatch, state } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, loadRagModels });

    await actions.onSaveEmbeddingSettings();

    expect(loadRagModels).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledWith({
      type: "rag_models_loaded",
      models: [{ key: "reranker", downloaded: true }],
    });
  });

  it("keeps the successful settings dispatch when the post-save model refresh fails", async () => {
    const updateWorkspaceSettings = vi.fn(async (settings) => settings);
    const loadRagModels = vi.fn(async () => {
      throw new Error("model list unavailable");
    });
    const { actions, dispatch, state } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, loadRagModels });

    await actions.onSaveEmbeddingSettings();

    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      type: "workspace_settings_loaded",
      settings: expect.objectContaining({ ragEmbeddingApiKey: "" }),
    }));
    expect(dispatch).toHaveBeenCalledWith({
      type: "load_failed",
      message: "model list unavailable",
    });
  });

  it("reuses one in-flight request for concurrent identical embedding saves", async () => {
    let resolveSave;
    const updateWorkspaceSettings = vi.fn(() => new Promise((resolve) => {
      resolveSave = resolve;
    }));
    const loadRagModels = vi.fn(async () => []);
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, loadRagModels });

    const first = actions.onSaveEmbeddingSettings();
    const second = actions.onSaveEmbeddingSettings();
    await Promise.resolve();
    resolveSave({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingApiKeyMasked: "****",
      hasRagEmbeddingApiKey: true,
    });
    await Promise.all([first, second]);

    expect(updateWorkspaceSettings).toHaveBeenCalledTimes(1);
  });

  it("saves the latest snapshot when concurrent embedding saves differ", async () => {
    let resolveFirst;
    const updateWorkspaceSettings = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => {
        resolveFirst = resolve;
      }))
      .mockImplementation(async (settings) => settings);
    const loadRagModels = vi.fn(async () => []);
    const { actions, dispatch, state } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, loadRagModels });

    const first = actions.onSaveEmbeddingSettings();
    state.ui = {
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-updated",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "updated-key",
    };
    const second = actions.onSaveEmbeddingSettings.call(state);
    resolveFirst({ ragEmbeddingModel: "old-model" });
    await Promise.all([first, second]);

    expect(updateWorkspaceSettings).toHaveBeenCalledTimes(2);
    expect(updateWorkspaceSettings.mock.calls[1][0].ragEmbeddingModel).toBe("text-embedding-updated");
    const staleDispatch = dispatch.mock.calls.some((call) => call[0]?.settings?.ragEmbeddingModel === "old-model");
    expect(staleDispatch).toBe(false);
  });

  it("clears the embedding save lock after a failure so retry can save again", async () => {
    const updateWorkspaceSettings = vi.fn()
      .mockRejectedValueOnce(new Error("network unavailable"))
      .mockImplementation(async (settings) => settings);
    const { actions } = buildActions({
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "draft-key",
    }, { updateWorkspaceSettings, loadRagModels: vi.fn(async () => []) });

    await actions.onSaveEmbeddingSettings();
    await actions.onSaveEmbeddingSettings();

    expect(updateWorkspaceSettings).toHaveBeenCalledTimes(2);
  });
});
