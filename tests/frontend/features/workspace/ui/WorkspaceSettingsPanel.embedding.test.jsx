import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { describe, expect, it, vi } from "vitest";

import { WorkspaceSettingsPanel } from "@src/local-features/workspace/ui/WorkspaceSettingsPanel";
import { defaultLocalUiSettings } from "@src/local-features/workspace/model/localUiSettings";

describe("WorkspaceSettingsPanel cloud embedding", () => {
  it("keeps the API key draft editable and does not auto-save it on blur", async () => {
    const initialUi = {
      ...defaultLocalUiSettings,
      llmProvider: "ollama",
      openaiBaseUrl: "http://127.0.0.1:11434",
      openaiModel: "qwen2.5:7b",
      asrProvider: "aliyun_bailian",
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "",
      hasRagEmbeddingApiKey: true,
      ragEmbeddingApiKeyMasked: "****key",
    };
    const harness = {
      onChangeSetting: vi.fn(),
      onSaveEmbeddingSettings: vi.fn(),
      onTestEmbeddingConnection: vi.fn(async () => ({ ok: true, message: "ok" })),
    };
    const { container } = render(<SettingsHarness initialUi={initialUi} harness={harness} />);
    container.querySelector('[data-testid="settings-mobile-tabs"]')?.remove();

    fireEvent.click(screen.getAllByRole("button", { name: /对话管理/ })[0]);
    const apiKey = screen.getByLabelText("API Key");
    fireEvent.change(apiKey, { target: { value: "draft-key" } });
    fireEvent.blur(apiKey);
    await waitFor(() => expect(apiKey.value).toBe("draft-key"));

    expect(apiKey.value).toBe("draft-key");
    expect(harness.onChangeSetting).toHaveBeenCalledWith("ragEmbeddingApiKey", "draft-key");
    expect(harness.onSaveEmbeddingSettings).not.toHaveBeenCalled();
  });

  it("tests a new API key draft without blur-saving it first", async () => {
    const initialUi = {
      ...defaultLocalUiSettings,
      llmProvider: "ollama",
      openaiBaseUrl: "http://127.0.0.1:11434",
      openaiModel: "qwen2.5:7b",
      asrProvider: "aliyun_bailian",
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "text-embedding-test",
      ragEmbeddingEndpoint: "https://embedding.example/v1/embeddings",
      ragEmbeddingDimensions: 1536,
      ragEmbeddingApiKey: "",
      hasRagEmbeddingApiKey: false,
    };
    const harness = {
      onChangeSetting: vi.fn(),
      onSaveEmbeddingSettings: vi.fn(),
      onTestEmbeddingConnection: vi.fn(async () => ({ ok: true, message: "ok" })),
    };
    const { container } = render(<SettingsHarness initialUi={initialUi} harness={harness} />);
    container.querySelector('[data-testid="settings-mobile-tabs"]')?.remove();

    fireEvent.click(screen.getAllByRole("button", { name: /对话管理/ })[0]);
    const apiKey = screen.getByLabelText("API Key");
    apiKey.focus();
    fireEvent.change(apiKey, { target: { value: "draft-key" } });
    const testButton = screen.getByRole("button", { name: "测试连接" });
    expect(fireEvent.mouseDown(testButton)).toBe(false);
    fireEvent.click(testButton);
    await waitFor(() => expect(harness.onTestEmbeddingConnection).toHaveBeenCalledTimes(1));

    expect(harness.onSaveEmbeddingSettings).not.toHaveBeenCalled();

    const saveButton = screen.getByRole("button", { name: "保存并重建索引" });
    expect(fireEvent.mouseDown(saveButton)).toBe(false);
    fireEvent.click(saveButton);
    await waitFor(() => expect(harness.onSaveEmbeddingSettings).toHaveBeenCalledTimes(1));
  });

  it("discovers embedding models and fills dimensions from the selected model", async () => {
    const initialUi = {
      ...defaultLocalUiSettings,
      llmProvider: "ollama",
      openaiBaseUrl: "http://127.0.0.1:11434",
      openaiModel: "qwen2.5:7b",
      asrProvider: "aliyun_bailian",
      ragEmbeddingProvider: "openai_compatible",
      ragEmbeddingModel: "",
      ragEmbeddingEndpoint: "https://emrank.tech/v1",
      ragEmbeddingDimensions: null,
      ragEmbeddingApiKey: "draft-key",
      hasRagEmbeddingApiKey: false,
    };
    const harness = {
      onChangeSetting: vi.fn(),
      onSaveEmbeddingSettings: vi.fn(),
      onTestEmbeddingConnection: vi.fn(async () => ({ ok: true, message: "ok" })),
      onDiscoverEmbeddingModels: vi.fn(async () => [
        { id: "BAAI/bge-m3", defaultDimensions: 1024 },
      ]),
    };
    render(<SettingsHarness initialUi={initialUi} harness={harness} />);

    fireEvent.click(screen.getAllByRole("button", { name: /对话管理/ })[0]);
    fireEvent.click(screen.getByRole("button", { name: "拉取模型" }));

    await waitFor(() => expect(harness.onDiscoverEmbeddingModels).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(harness.onChangeSetting).toHaveBeenCalledWith("ragEmbeddingModel", "BAAI/bge-m3"));
    expect(harness.onChangeSetting).toHaveBeenCalledWith("ragEmbeddingDimensions", 1024);
  });
});

function SettingsHarness({ initialUi, harness }) {
  const [ui, setUi] = React.useState(initialUi);
  return (
    <WorkspaceSettingsPanel
      ui={ui}
      initialTab="rag"
      onChangeSetting={(key, value) => {
        harness.onChangeSetting(key, value);
        setUi((current) => ({ ...current, [key]: value }));
      }}
      onSaveEmbeddingSettings={harness.onSaveEmbeddingSettings}
      onTestEmbeddingConnection={() => harness.onTestEmbeddingConnection()}
      onDiscoverEmbeddingModels={harness.onDiscoverEmbeddingModels}
      onClose={vi.fn()}
    />
  );
}
