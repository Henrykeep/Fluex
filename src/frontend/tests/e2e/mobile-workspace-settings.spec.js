import { expect, test } from "@playwright/test";

const series = {
  id: "series-mobile",
  title: "移动端响应式测试系列",
  kind: "standard",
  is_linked: false,
  videos: [{
    id: "video-mobile",
    title: "移动端响应式测试视频",
    source_name: "mobile-test.mp4",
    source_type: "video",
    processed: true,
    has_transcript: true,
    status: "ready",
    is_linked: false,
    duration_seconds: 61,
  }],
};

async function mockWorkspaceApi(page) {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;
    if (!pathname.startsWith("/api/")) return route.continue();
    const json = (payload, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });
    if (pathname === "/api/health") return json({ status: "ok" });
    if (pathname === "/api/jobs") return json({ jobs: [] });
    if (pathname === "/api/videos") return json({ workspace: { id: "workspace-mobile", title: "VSummary" }, series: [series] });
    if (pathname === "/api/workspace/index/status") {
      const query = new URLSearchParams(url.search);
      return json({
        status: "succeeded", index_state: "ready", video_states: {}, series_id: query.get("series_id"),
        requested_revision: 1, completed_revision: 1,
      });
    }
    if (pathname === `/api/videos/${series.id}/${series.videos[0].id}/tools`) {
      return json({
        overview: { id: "overview", title: "AI 概括", available: true, generated: true, status: "ready", preview_url: null, subtitle_url: null },
        transcript: { id: "transcript", title: "原始转写", available: true, generated: true, status: "ready", preview_url: null, subtitle_url: null },
        mindmap: { id: "mindmap", title: "思维导图", available: true, generated: false, status: "ready", preview_url: null, subtitle_url: null },
        knowledgeCards: { id: "knowledge-cards", title: "知识卡片", available: true, generated: false, status: "ready", preview_url: null, subtitle_url: null },
        courseware: { id: "courseware", title: "课件", available: true, generated: false, status: "ready", preview_url: null, subtitle_url: null },
        aiSummary: { id: "ai-summary", title: "AI 概括", available: true, generated: false, status: "blocked", preview_url: null, subtitle_url: null },
        notes: { id: "notes", title: "笔记", available: true, generated: true, status: "ready", preview_url: null, subtitle_url: null },
      });
    }
    if (pathname === `/api/videos/${series.id}/${series.videos[0].id}/summary`) {
      return json({
        summary: {
          title: "移动端响应式测试视频",
          one_sentence_summary: "摘要已生成",
          chapters: [],
          generation_warnings: [],
          key_takeaways: [],
        },
      });
    }
    if (pathname === "/api/settings") return json({});
    if (pathname === "/api/provider-settings") {
      return json({ llm_provider: "openai", openai_base_url: "", openai_model: "gpt-test", has_openai_api_key: false, openai_api_key_masked: "", hf_endpoint: "" });
    }
    if (pathname === "/api/provider-settings/usage") return json({ range: "7d", total: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 }, by_category: [], by_provider: [], recent: [], timeline: [] });
    if (pathname === "/api/application-update") return json({ installation_kind: "source", current_version: "v.Source", update_available: false, can_apply: false, requires_full_package: false, message: "" });
    if (pathname.startsWith("/api/asr/") || pathname === "/api/rag/models") return json([]);
    if (pathname === "/api/agent/context/usage") {
      return json({
        session_id: "series-mobile/video-mobile", scope_type: "video", memory_key: "series-mobile/video-mobile",
        estimated_total_tokens: 0, window_tokens: 32000, reserved_output_tokens: 4096,
        warning_threshold_tokens: 24000, compact_threshold_tokens: 28000, blocking_threshold_tokens: 30000,
        remaining_tokens: 32000, usage_percent: 0, level: "ok", sources: [],
      });
    }
    return json({});
  });
}

async function expectNoHorizontalOverflow(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBe(0);
}

async function getRenderedBox(locator) {
  return locator.evaluate((element) => {
    const { width, height } = element.getBoundingClientRect();
    return { width, height };
  });
}

async function expectMinimumRenderedSize(locator, minimum = 40) {
  await expect(async () => {
    const box = await getRenderedBox(locator);
    expect(box.width).toBeGreaterThanOrEqual(minimum);
    expect(box.height).toBeGreaterThanOrEqual(minimum);
  }).toPass({ timeout: 1_000 });
}

const viewports = [
  { width: 360, height: 800 },
  { width: 390, height: 844 },
  { width: 430, height: 932 },
  { width: 844, height: 390 },
];

for (const viewport of viewports) {
  test(`workspace remains readable at ${viewport.width}x${viewport.height}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await mockWorkspaceApi(page);
    await page.goto("/");

    await expectNoHorizontalOverflow(page);
    if (viewport.width < 768) {
      await page.getByRole("button", { name: `打开 ${series.title}` }).click();
      await expect(page.getByRole("heading", { name: series.title, exact: true })).toBeVisible();
    }
    await page.evaluate(() => window.localStorage.setItem("vsummary:local-installation:sidebar-open", "false"));
    await page.reload();
    await expectNoHorizontalOverflow(page);
    const brand = page.getByRole("button", { name: "回到首页", exact: true });
    await expect(brand).toBeVisible();
    const brandBox = await brand.boundingBox();
    expect(brandBox?.width ?? 0).toBeGreaterThan(30);
    expect(brandBox?.height ?? 0).toBeGreaterThan(30);
    await expectNoHorizontalOverflow(page);

    const toolbar = page.locator("header");
    const settingsButton = toolbar.getByRole("button", { name: "打开界面设置", exact: true });
    await expectMinimumRenderedSize(settingsButton);
    const usageButton = toolbar.getByRole("button", { name: "打开用量统计" });
    await expectMinimumRenderedSize(usageButton);
    await page.screenshot({ path: `${testInfo.outputDir}/home-${viewport.width}x${viewport.height}.png`, fullPage: true });

    await settingsButton.click();
    const settingsPanel = page.getByRole("dialog", { name: "界面设置" });
    await expect(settingsPanel).toBeVisible();
    await expectNoHorizontalOverflow(page);

    const settingsContent = page.locator('[data-testid="settings-content"]');
    const contentBox = await settingsContent.boundingBox();
    expect(contentBox.width).toBeGreaterThan(300);
    if (viewport.width < 768) {
      expect(await page.locator('[data-testid="settings-mobile-tabs"] button').count()).toBe(7);
    }
    const closeButton = page.getByRole("button", { name: "关闭面板" });
    await expect(closeButton).toBeVisible();
    await expectMinimumRenderedSize(closeButton);
    await page.screenshot({ path: `${testInfo.outputDir}/settings-${viewport.width}x${viewport.height}.png`, fullPage: true });

    if (viewport.width < 768) {
      await page.getByRole("button", { name: "模型供应商" }).click();
      await expect(page.getByRole("heading", { name: "模型供应商" })).toBeVisible();
      await expectNoHorizontalOverflow(page);
    } else {
      const updateTab = page.getByRole("button", { name: "应用更新" });
      const resetButton = page.getByRole("button", { name: "恢复默认设置" });
      const dialogElement = await settingsPanel.elementHandle();
      await updateTab.evaluate((element) => element.closest(".overflow-y-auto")?.scrollTo({ top: element.offsetTop }));
      await resetButton.evaluate((element) => element.closest(".overflow-y-auto")?.scrollTo({ top: element.offsetTop }));
      await expect(async () => {
        expect(await updateTab.evaluate((element, dialog) => {
          const box = element.getBoundingClientRect();
          return document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)?.closest('[aria-label="界面设置"]') === dialog;
        }, dialogElement)).toBe(true);
        expect(await resetButton.evaluate((element, dialog) => {
          const box = element.getBoundingClientRect();
          return document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)?.closest('[aria-label="界面设置"]') === dialog;
        }, dialogElement)).toBe(true);
      }).toPass({ timeout: 1_000 });
      await updateTab.click();
      await expect(page.getByRole("heading", { name: "应用更新" })).toBeVisible();
      await expectNoHorizontalOverflow(page);
    }
  });
}
