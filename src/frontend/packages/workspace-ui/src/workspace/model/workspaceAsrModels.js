// Cloud ASR providers transcribe remotely, so no local Whisper model has to be
// downloaded for generation to start.
const CLOUD_ASR_PROVIDERS = new Set(["aliyun_bailian", "deepgram"]);

export function isCloudAsrProvider(provider) {
  return CLOUD_ASR_PROVIDERS.has(provider);
}

// The local model the generation footer must gate on, or null when the selected
// provider runs in the cloud or the model list has not loaded yet.
export function selectRequiredLocalAsrModel({ asrProvider, asrModelQuality, models }) {
  if (isCloudAsrProvider(asrProvider)) {
    return null;
  }
  return models?.find((model) => model.id === asrModelQuality) ?? null;
}
