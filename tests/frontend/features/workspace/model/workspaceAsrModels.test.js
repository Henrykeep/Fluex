import { describe, expect, it } from "vitest";

import {
  isCloudAsrProvider,
  selectRequiredLocalAsrModel,
} from "@workspace/workspace/model/workspaceAsrModels";

const models = [
  { id: "large-v3-turbo", label: "Large V3 Turbo", downloaded: false },
  { id: "small", label: "Small", downloaded: true },
];

describe("selectRequiredLocalAsrModel", () => {
  it("returns the selected model for local providers", () => {
    expect(selectRequiredLocalAsrModel({
      asrProvider: "faster_whisper",
      asrModelQuality: "large-v3-turbo",
      models,
    })).toBe(models[0]);
    expect(selectRequiredLocalAsrModel({
      asrProvider: "whisper_cpp",
      asrModelQuality: "small",
      models,
    })).toBe(models[1]);
  });

  it("does not require a local model when a cloud provider is selected", () => {
    for (const asrProvider of ["aliyun_bailian", "deepgram"]) {
      expect(selectRequiredLocalAsrModel({
        asrProvider,
        asrModelQuality: "large-v3-turbo",
        models,
      })).toBeNull();
    }
  });

  it("treats a missing provider as local and tolerates an unloaded model list", () => {
    expect(selectRequiredLocalAsrModel({
      asrProvider: undefined,
      asrModelQuality: "small",
      models,
    })).toBe(models[1]);
    expect(selectRequiredLocalAsrModel({
      asrProvider: "faster_whisper",
      asrModelQuality: "large-v3-turbo",
      models: undefined,
    })).toBeNull();
  });
});

describe("isCloudAsrProvider", () => {
  it("only reports the remote providers", () => {
    expect(isCloudAsrProvider("aliyun_bailian")).toBe(true);
    expect(isCloudAsrProvider("deepgram")).toBe(true);
    expect(isCloudAsrProvider("faster_whisper")).toBe(false);
    expect(isCloudAsrProvider("whisper_cpp")).toBe(false);
    expect(isCloudAsrProvider(undefined)).toBe(false);
  });
});
