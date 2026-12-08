import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { afterAll, describe, expect, test } from "vitest";
// Tests live outside the frontend Vite root, so point at its copy explicitly.
import { fromMarkdown } from "../../../src/frontend/node_modules/mdast-util-from-markdown/index.js";
import {
  patchAutolinkLiteralSource,
  safariLookbehindCompat,
} from "../../../src/frontend/scripts/vite-plugin-safari-lookbehind.mjs";

// Vitest runs with the frontend package as its root (the config lives there).
const workspaceNodeModules = join(process.cwd(), "node_modules");
const dependencyPath = join(workspaceNodeModules, "mdast-util-gfm-autolink-literal/lib/index.js");
const originalSource = await readFile(dependencyPath, "utf8");
const patchedSource = patchAutolinkLiteralSource(originalSource);

const tempDirs = [];

afterAll(async () => {
  await Promise.all(tempDirs.map((dir) => rm(dir, { recursive: true, force: true })));
});

let patchedModulePromise = null;

// `node_modules` always exists when the suite runs, so it is a safe parent even
// after a clean `npm ci`; modules written there can still resolve bare imports.
function importPatchedDependency() {
  patchedModulePromise ??= (async () => {
    const tempDir = await mkdtemp(join(workspaceNodeModules, ".safari-lookbehind-"));
    tempDirs.push(tempDir);
    const patchedPath = join(tempDir, "index.mjs");
    await writeFile(patchedPath, patchedSource);
    return import(`${pathToFileURL(patchedPath).href}?v=${Date.now()}`);
  })();
  return patchedModulePromise;
}

function renderEmailAutolinks(module, markdown) {
  return fromMarkdown(markdown, {
    mdastExtensions: [module.gfmAutolinkLiteralFromMarkdown()],
  });
}

const samples = [
  "联系 foo@example.com 获取",
  "foo@example.com",
  "（foo@example.com）",
  "see /foo@example.com",
  "a foo@example.com b bar@example.com c",
  "x/y+z@w.com",
  "foo+bar@example.com tail",
  "label foo@example.com- not",
  "xfoo@example.com y",
  "éfoo@example.com",
  "😀foo@example.com",
  "foo@example.com.",
  "a@b.co,c@d.co",
  "mail:foo@example.com",
  "a.foo+tag@example.co.uk",
  "foo@example.com-",
  "foo@example.com_",
  "foo@example.com1",
  "中文foo@example.com中文",
  "foo@example",
  "user_name@sub.example.org",
  "a b@c.d e",
  "",
  "foo@bar@baz.com",
];

describe("safari lookbehind compatibility", () => {
  test("removes the lookbehind from the real dependency without leaving one behind", () => {
    expect(originalSource).toContain("(?<=");
    expect(patchedSource).not.toContain("(?<=");
  });

  test("keeps the parser output identical for email autolinks", async () => {
    const original = await import(pathToFileURL(dependencyPath).href);
    const patched = await importPatchedDependency();

    for (const sample of samples) {
      expect(renderEmailAutolinks(patched, sample), sample).toEqual(renderEmailAutolinks(original, sample));
    }
  });

  test("still links addresses and leaves surrounding text untouched", async () => {
    const patched = await importPatchedDependency();
    const tree = renderEmailAutolinks(patched, "联系 foo@example.com 获取");
    const children = tree.children[0].children;

    expect(children).toEqual([
      { type: "text", value: "联系 " },
      {
        type: "link",
        title: null,
        url: "mailto:foo@example.com",
        children: [{ type: "text", value: "foo@example.com" }],
      },
      { type: "text", value: " 获取" },
    ]);
  });

  test("does not link an address after a slash", async () => {
    const patched = await importPatchedDependency();
    const tree = renderEmailAutolinks(patched, "see /foo@example.com");
    expect(JSON.stringify(tree)).not.toContain("mailto:");
  });

  test("only transforms the autolink literal module", () => {
    const plugin = safariLookbehindCompat();
    expect(plugin.transform(originalSource, "/workspace/src/other.js")).toBeNull();
    expect(plugin.transform(originalSource, "D:\\workspace\\node_modules\\mdast-util-gfm-autolink-literal\\lib\\index.js")).toBe(patchedSource);
    expect(plugin.transform(originalSource, "/workspace/node_modules/mdast-util-gfm-autolink-literal/lib/index.js?v=1234")).toBe(patchedSource);
  });

  test("is wired into the Vite config used by dev and build", async () => {
    // Executing vite.config.js loads esbuild, which cannot run under jsdom, so
    // assert the wiring from the source: a disconnected plugin must fail here.
    const configSource = await readFile(join(process.cwd(), "vite.config.js"), "utf8");
    expect(configSource).toContain('from "./scripts/vite-plugin-safari-lookbehind.mjs"');
    expect(configSource).toMatch(/safariLookbehindCompat\(\)/);
    expect(configSource).toContain('"mdast-util-gfm-autolink-literal"');
  });
});
