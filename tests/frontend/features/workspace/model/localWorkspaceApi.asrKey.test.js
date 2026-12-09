import { describe, expect, it, vi } from "vitest";

import { createLocalWorkspaceApi } from "@src/local-features/api/localWorkspaceApi";

function buildApi() {
  const fetchJson = vi.fn(async () => ({}));
  const api = createLocalWorkspaceApi({
    fetchJson,
    toProgressSnapshot: (value) => value,
    loadProviderUsage: vi.fn(),
  });
  return { api, fetchJson };
}

async function submittedAsrApiKey(settings) {
  const { api, fetchJson } = buildApi();
  await api.updateWorkspaceSettings(settings);
  const request = fetchJson.mock.calls[0][1];
  return JSON.parse(request.body).asr_api_key;
}

describe("workspace settings ASR key payload", () => {
  it("sends an explicit empty string when an edited key is cleared", async () => {
    await expect(submittedAsrApiKey({
      asrProvider: "deepgram",
      asrApiKey: "",
      asrApiKeyDirty: true,
    })).resolves.toBe("");
  });

  it("sends the trimmed draft when an edited key is present", async () => {
    await expect(submittedAsrApiKey({
      asrProvider: "deepgram",
      asrApiKey: "  new-key  ",
      asrApiKeyDirty: true,
    })).resolves.toBe("new-key");
  });

  it("keeps the saved key when the field was not edited", async () => {
    await expect(submittedAsrApiKey({
      asrProvider: "deepgram",
      asrApiKey: "",
      asrApiKeyDirty: false,
    })).resolves.toBeNull();
  });
});
