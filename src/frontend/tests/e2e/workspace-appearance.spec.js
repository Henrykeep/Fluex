import { test, expect } from "@playwright/test";

const coverUrls = [
  "/example-media/writing-and-ai/cover.jpg",
  "/example-media/vsummary-agent/cover.jpg",
  "/example-media/long-video-summary/cover.jpg",
];

function makeSeries(id, title, count, offset = 0) {
  return {
    id,
    title,
    kind: "standard",
    videos: Array.from({ length: count }, (_, index) => ({
      id: `${id}-${index}`,
      title: `${title} · 第 ${index + 1} 集`,
      source_name: "设计验收数据",
      source_type: "video",
      processed: true,
      has_transcript: true,
      status: "completed",
      is_linked: false,
      cover_url: coverUrls[(index + offset) % coverUrls.length],
      duration_seconds: 1800 + index * 300,
      updated_at: `2026-12-0${Math.max(1, 8 - index)}T08:00:00.000Z`,
    })),
  };
}

const library = {
  workspace: { id: "appearance-test", title: "VSummary" },
  series: [
    makeSeries("design", "设计、技术与未来工作", 3),
    makeSeries("product", "AI 产品研究", 1, 1),
    makeSeries("podcast", "播客：知识的复利", 2, 2),
  ],
};

async function mockWorkspace(page) {
  await page.route("**/api/**", async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (!pathname.startsWith("/api/")) return route.continue();
    const json = (payload) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload) });
    if (pathname === "/api/health") return json({ status: "ok" });
    if (pathname === "/api/videos") return json(library);
    if (pathname === "/api/jobs") return json({ items: [], total: 0 });
    if (pathname === "/api/workspace/index/status") return json({ index_state: "ready", video_states: {}, status: "idle" });
    if (pathname === "/api/application-update") return json({ installation_kind: "source", current_version: "v.Test", update_available: false, can_apply: false, requires_full_package: false, message: "测试版本" });
    if (pathname === "/api/settings") return json({ theme: "light" });
    if (pathname === "/api/provider-settings") return json({ llm_provider: "openai", openai_base_url: "", openai_model: "gpt-5", has_openai_api_key: true, openai_api_key_masked: "••••••••", hf_endpoint: "" });
    if (pathname === "/api/provider-settings/usage") return json({ range: "7d", total: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 }, by_category: [], by_provider: [], recent: [], timeline: [] });
    if (pathname === "/api/legacy-migration/latest") return json(null);
    if (pathname === "/api/preferences") return json({});
    if (pathname.startsWith("/api/asr/") || pathname === "/api/rag/models") return json([]);
    return json({});
  });
}

const appearances = [
  { id: "lumen", name: "Lumen", dark: false },
  { id: "ios", name: "iOS", dark: false },
  { id: "openai", name: "OpenAI", dark: true },
  { id: "claude", name: "Claude", dark: false },
  { id: "notion", name: "Notion", dark: false },
];

test("five appearance presets switch, persist, and render the populated library", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await mockWorkspace(page);
  await page.goto("/");
  await page.screenshot({ path: testInfo.outputPath("appearance-initial.png"), fullPage: true });
  await expect(page.locator(".library-overview")).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole("button", { name: "打开 设计、技术与未来工作" })).toBeVisible();

  for (const appearance of appearances) {
    await page.getByRole("button", { name: "选择界面风格", exact: true }).click();
    await page.getByRole("button", { name: `使用 ${appearance.name} 风格`, exact: true }).click();
    await expect(page.locator("html")).toHaveAttribute("data-workspace-appearance", appearance.id);
    await expect(page.locator("html")).toHaveClass(appearance.dark ? /(^|\s)dark(\s|$)/ : /^(?!.*\bdark\b).*$/);
    const stored = await page.evaluate(() => window.localStorage.getItem("vsummary:local-installation:workspace-appearance"));
    expect(stored).toBe(appearance.id);
    await page.getByRole("button", { name: "完成", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "选择界面风格" })).toHaveCount(0);
    await expect(page.locator(".library-overview")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`appearance-${appearance.id}.png`), fullPage: true });
  }

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-workspace-appearance", "notion");
  await expect(page.locator(".library-overview")).toBeVisible();
  await expect(page.getByRole("button", { name: "选择界面风格", exact: true })).toHaveAttribute("title", "界面风格：Notion");
});

test("library search, selection, navigation, and import stay operational", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await mockWorkspace(page);
  await page.goto("/");
  const search = page.getByRole("searchbox", { name: "搜索系列或视频" });
  await search.fill("设计");
  await expect(page.getByRole("button", { name: "打开 设计、技术与未来工作", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "打开 AI 产品研究", exact: true })).toHaveCount(0);
  await search.fill("");
  await expect(page.getByRole("button", { name: "打开 AI 产品研究", exact: true })).toBeVisible();

  const sortByName = page.getByRole("button", { name: "名称", exact: true });
  await sortByName.click();
  await expect(sortByName).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "批量管理", exact: true }).click();
  const selectSeries = page.getByRole("button", { name: "选择 设计、技术与未来工作", exact: true });
  await selectSeries.click();
  await expect(selectSeries).toHaveAttribute("aria-pressed", "true");
  const selection = page.getByRole("group", { name: "批量选择系列" });
  await expect(selection).toBeVisible();
  await selection.getByRole("button", { name: "取消", exact: true }).click();
  await expect(selectSeries).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "完成", exact: true }).click();

  await page.getByRole("button", { name: "打开 AI 产品研究", exact: true }).click();
  await expect(page.getByRole("heading", { name: "AI 产品研究", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "回到首页", exact: true }).click();
  await expect(page.locator(".library-overview")).toBeVisible();
  await page.getByRole("button", { name: "新建总结", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByRole("button", { name: "关闭导入", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("empty library offers a restrained import flow and real examples", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await mockWorkspace(page);
  await page.route("**/api/videos", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ workspace: { id: "empty-workspace", title: "VSummary" }, series: [] }),
  }));
  await page.goto("/");
  await expect(page.locator(".library-welcome")).toBeVisible();
  await expect(page.getByRole("heading", { name: "把视频读成笔记。", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /新建总结/ })).toBeVisible();
  await expect(page.locator(".library-examples-section")).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("library-empty-lumen.png"), fullPage: true });
});

test("appearance picker and library remain within a mobile viewport", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockWorkspace(page);
  await page.goto("/");
  await expect(page.locator(".library-overview")).toBeVisible();
  await page.getByRole("button", { name: "选择界面风格", exact: true }).click();
  await page.getByRole("button", { name: "使用 iOS 风格", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-workspace-appearance", "ios");
  await page.getByRole("button", { name: "完成", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "选择界面风格" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "新建总结", exact: true })).toBeVisible();
  const dimensions = await page.evaluate(() => ({ body: document.body.scrollWidth, root: document.documentElement.clientWidth }));
  expect(dimensions.body).toBeLessThanOrEqual(dimensions.root);
  await page.screenshot({ path: testInfo.outputPath("appearance-ios-mobile.png"), fullPage: true });
});
