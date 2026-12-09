import {
  AudioLines,
  BarChart3,
  ChevronRight,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Settings2,
} from "lucide-react";
import { WorkspaceAppearanceMenu } from "./WorkspaceAppearanceMenu";

function DefaultBrand() {
  return (
    <span className="workspace-brand">
      <span className="workspace-brand-mark" aria-hidden="true"><AudioLines size={19} strokeWidth={2.2} /></span>
      <span className="workspace-brand-word">Fluex<span>.</span></span>
    </span>
  );
}

export function WorkspaceShellHeader({
  activeSeries,
  onEnterLibraryHome,
  settingsOpen,
  onToggleSettingsPanel,
  isSidebarOpen,
  onToggleSidebar,
  onToggleChatDrawer,
  chatDrawerOpen = false,
  onOpenUsagePage,
  toolbarExtras,
  toolbarTrailing,
  toolbarButtons,
  brand,
  appearance,
  appearances,
  onAppearanceChange,
}) {
  const brandContent = brand ?? <DefaultBrand />;
  return (
    <header className="workspace-toolbar-surface workspace-shell-header @container" role="toolbar" aria-label="工作区工具栏">
      <div className="flex min-w-0 flex-1 items-center gap-1.5 @[520px]:gap-2.5">
        {onToggleSidebar ? (
          <button
            type="button"
            onClick={onToggleSidebar}
            className="workspace-toolbar-button h-10 w-10 shrink-0 px-0"
            aria-label={isSidebarOpen ? "收起视频列表" : "展开视频列表"}
          >
            {isSidebarOpen ? <PanelLeftClose size={18} /> : <PanelLeftOpen size={18} />}
          </button>
        ) : null}
        {onEnterLibraryHome ? (
          <button type="button" onClick={onEnterLibraryHome} aria-label="回到首页" className="workspace-brand-button shrink-0">
            {brandContent}
          </button>
        ) : <div className="shrink-0">{brandContent}</div>}
        {activeSeries ? (
          <div className={`min-w-0 flex-1 items-center gap-1.5 ${isSidebarOpen ? "hidden @[1120px]:flex" : "hidden @[580px]:flex"}`}>
            <ChevronRight size={14} className="shrink-0 text-ghost" aria-hidden="true" />
            <span className="min-w-0 max-w-72 truncate text-sm font-medium text-subtle" title={activeSeries.title}>{activeSeries.title}</span>
          </div>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-1 @[640px]:gap-1.5">
        {appearance && appearances ? (
          <WorkspaceAppearanceMenu appearance={appearance} appearances={appearances} onAppearanceChange={onAppearanceChange} />
        ) : null}
        {toolbarExtras}
        <span className="workspace-toolbar-divider hidden @[500px]:block" aria-hidden="true" />
        {onToggleChatDrawer ? (
          <button
            type="button"
            className={`workspace-toolbar-button h-10 w-10 px-0 @[880px]:w-auto @[880px]:px-2.5 ${chatDrawerOpen ? "is-active" : ""}`}
            onClick={onToggleChatDrawer}
            title={toolbarButtons?.assistant?.label ?? "打开分析助手"}
            aria-label={toolbarButtons?.assistant?.label ?? "打开分析助手"}
            aria-expanded={chatDrawerOpen}
          >
            {toolbarButtons?.assistant?.icon ?? <MessageSquare size={17} strokeWidth={1.9} />}
            <span className="hidden @[880px]:inline">问 AI</span>
          </button>
        ) : null}
        {toolbarTrailing}
        {onOpenUsagePage ? (
          <button
            type="button"
            className={`workspace-toolbar-button h-10 w-10 px-0 ${toolbarButtons?.usage?.text ? "@[640px]:w-auto @[640px]:px-2.5" : ""}`}
            onClick={onOpenUsagePage}
            title={toolbarButtons?.usage?.label ?? "打开用量统计"}
            aria-label={toolbarButtons?.usage?.label ?? "打开用量统计"}
          >
            {toolbarButtons?.usage?.icon ?? <BarChart3 size={17} strokeWidth={1.9} />}
            {toolbarButtons?.usage?.text ? <span className="hidden text-xs font-medium @[640px]:inline">{toolbarButtons.usage.text}</span> : null}
          </button>
        ) : null}
        {onToggleSettingsPanel ? (
          <button
            type="button"
            className={`workspace-toolbar-button h-10 w-10 px-0 ${settingsOpen ? "is-active" : ""}`}
            onClick={onToggleSettingsPanel}
            title={toolbarButtons?.settings?.label ?? "打开界面设置"}
            aria-label={toolbarButtons?.settings?.label ?? "打开界面设置"}
            aria-expanded={settingsOpen}
          >
            {toolbarButtons?.settings?.icon ?? <Settings2 size={17} strokeWidth={1.9} />}
          </button>
        ) : null}
      </div>
    </header>
  );
}
