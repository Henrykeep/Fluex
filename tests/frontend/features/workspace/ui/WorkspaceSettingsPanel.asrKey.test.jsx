import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";
import { describe, expect, it, vi } from "vitest";

import { defaultLocalUiSettings } from "@src/local-features/workspace/model/localUiSettings";
import { WorkspaceSettingsPanel } from "@src/local-features/workspace/ui/WorkspaceSettingsPanel";

function SettingsHarness({ initialUi, harness }) {
  const [ui, setUi] = React.useState(initialUi);
  return (
    <WorkspaceSettingsPanel
      ui={ui}
      initialTab="ai"
      fasterWhisperModels={[]}
      ragModels={[]}
      onChangeSetting={(key, value) => {
        harness.onChangeSetting(key, value);
        setUi((current) => ({ ...current, [key]: value }));
      }}
      onSaveAsrSettings={harness.onSaveAsrSettings}
      onClearAsrApiKey={harness.onClearAsrApiKey}
      onRevealAsrApiKey={harness.onRevealAsrApiKey}
      onTestAsrConnection={harness.onTestAsrConnection}
      onClose={vi.fn()}
    />
  );
}

function buildUi(overrides = {}) {
  return {
    ...defaultLocalUiSettings,
    asrProvider: "deepgram",
    asrCloudModel: "nova-3",
    asrBaseUrl: "https://api.deepgram.com",
    asrApiKey: "",
    asrApiKeyDirty: false,
    asrApiKeyMasked: "cf32****db75",
    hasAsrApiKey: true,
    runtimeCapabilities: { fasterWhisperAvailable: true },
    ...overrides,
  };
}

function buildHarness() {
  return {
    onChangeSetting: vi.fn(),
    onSaveAsrSettings: vi.fn(),
    onClearAsrApiKey: vi.fn(),
    onRevealAsrApiKey: vi.fn(),
    onTestAsrConnection: vi.fn(),
  };
}

describe("WorkspaceSettingsPanel ASR key", () => {
  it("keeps the typed draft in the input instead of replacing it with the saved mask", () => {
    const harness = buildHarness();
    render(<SettingsHarness initialUi={buildUi()} harness={harness} />);

    const input = screen.getByLabelText("API Key");
    expect(input.value).toBe("");
    expect(input.placeholder).toBe("cf32****db75");

    fireEvent.change(input, { target: { value: "cf32edd84e3626fd426035fb4216f3b0ac06db75" } });

    expect(input.value).toBe("cf32edd84e3626fd426035fb4216f3b0ac06db75");
    expect(harness.onChangeSetting).toHaveBeenCalledWith(
      "asrApiKey",
      "cf32edd84e3626fd426035fb4216f3b0ac06db75",
    );
  });

  it("shows an explicit delete action for a saved ASR key", () => {
    const harness = buildHarness();
    render(<SettingsHarness initialUi={buildUi()} harness={harness} />);

    fireEvent.click(screen.getByRole("button", { name: "删除密钥" }));

    expect(harness.onClearAsrApiKey).toHaveBeenCalledTimes(1);
  });
});
