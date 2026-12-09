import { useEffect, useMemo, useState } from "react";

export const DEFAULT_WORKSPACE_APPEARANCE = "lumen";

export const WORKSPACE_APPEARANCES = [
  {
    id: "lumen",
    name: "Lumen",
    origin: "Fluex 原创",
    description: "克制留白、墨色层级与沉静的森林绿。",
    mode: "adaptive",
    preview: { canvas: "#f3f3ef", surface: "#fffffd", ink: "#252522", accent: "#366654" },
  },
  {
    id: "ios",
    name: "iOS",
    origin: "轻盈玻璃",
    description: "通透材质、圆润控件与清晰的空间层次。",
    mode: "light",
    preview: { canvas: "#edf4ff", surface: "rgba(255,255,255,.78)", ink: "#17233a", accent: "#3777f6" },
  },
  {
    id: "openai",
    name: "OpenAI",
    origin: "专注暗色",
    description: "低亮度石墨色、紧凑排版与薄荷绿强调。",
    mode: "dark",
    preview: { canvas: "#0f100f", surface: "#191a18", ink: "#ecece8", accent: "#9de4c3" },
  },
  {
    id: "claude",
    name: "Claude",
    origin: "暖纸阅读",
    description: "暖纸底色、衬线标题与自然的陶土色。",
    mode: "light",
    preview: { canvas: "#f3efe7", surface: "#faf8f3", ink: "#302e2a", accent: "#c96545" },
  },
  {
    id: "notion",
    name: "Notion",
    origin: "极简文档",
    description: "单色界面、紧凑密度与近乎无边框的布局。",
    mode: "light",
    preview: { canvas: "#f7f7f5", surface: "#ffffff", ink: "#37352f", accent: "#37352f" },
  },
];

export function getWorkspaceAppearance(id) {
  return WORKSPACE_APPEARANCES.find((appearance) => appearance.id === id)
    ?? WORKSPACE_APPEARANCES.find((appearance) => appearance.id === DEFAULT_WORKSPACE_APPEARANCE);
}

export function resolveWorkspaceDarkMode(id, theme = "system", systemDark = false) {
  const appearance = getWorkspaceAppearance(id);
  if (appearance.mode === "dark") return true;
  if (appearance.mode === "light") return false;
  return theme === "dark" || (theme === "system" && Boolean(systemDark));
}

function systemPrefersDark() {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)").matches
    : false;
}

function applyWorkspaceAppearance(id, theme) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  const dark = resolveWorkspaceDarkMode(id, theme, systemPrefersDark());
  root.dataset.workspaceAppearance = getWorkspaceAppearance(id).id;
  root.classList.toggle("dark", dark);
  root.style.colorScheme = dark ? "dark" : "light";
}

/** A visual preset is separate from the host's persisted light/dark preference. */
export function useWorkspaceAppearance(storage, theme = "system") {
  const [appearanceId, setAppearanceId] = useState(() => {
    try {
      return getWorkspaceAppearance(storage?.getItem("workspace-appearance")).id;
    } catch {
      return DEFAULT_WORKSPACE_APPEARANCE;
    }
  });

  useEffect(() => {
    applyWorkspaceAppearance(appearanceId, theme);
  }, [appearanceId, theme]);

  const appearance = useMemo(() => getWorkspaceAppearance(appearanceId), [appearanceId]);
  const selectAppearance = (id) => {
    const next = getWorkspaceAppearance(id).id;
    setAppearanceId(next);
    applyWorkspaceAppearance(next, theme);
    try {
      storage?.setItem("workspace-appearance", next);
    } catch {
      // A blocked storage implementation must not prevent the visual preview.
    }
  };

  return { appearance, appearances: WORKSPACE_APPEARANCES, selectAppearance };
}
