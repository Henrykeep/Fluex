import { useState } from "react";
import { Check, Palette } from "lucide-react";
import { WorkspaceDialog } from "./shared/WorkspaceDialog";

function AppearancePreview({ appearance }) {
  const colors = appearance.preview;
  return (
    <span
      aria-hidden="true"
      className="appearance-preview"
      style={{
        "--preview-canvas": colors.canvas,
        "--preview-surface": colors.surface,
        "--preview-ink": colors.ink,
        "--preview-accent": colors.accent,
      }}
    >
      <span className="appearance-preview-rail"><i /><i /><i /></span>
      <span className="appearance-preview-content">
        <span className="appearance-preview-heading" />
        <span className="appearance-preview-copy" />
        <span className="appearance-preview-cards"><i /><i /><i /></span>
      </span>
    </span>
  );
}

export function WorkspaceAppearanceMenu({ appearance, appearances, onAppearanceChange }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`workspace-toolbar-button workspace-appearance-trigger h-10 w-10 px-0 @[780px]:w-auto @[780px]:px-2.5 ${open ? "is-active" : ""}`}
        onClick={() => setOpen(true)}
        title={`界面风格：${appearance.name}`}
        aria-label="选择界面风格"
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        <Palette size={17} strokeWidth={1.9} />
        <span className="hidden @[780px]:inline">{appearance.name}</span>
      </button>
      <WorkspaceDialog
        open={open}
        onClose={() => setOpen(false)}
        title="选择界面风格"
        eyebrow="MAKE IT YOURS"
        description="五套完整设计，即时预览。你的选择会保存在当前设备。"
        className="workspace-appearance-dialog max-w-3xl"
        footer={<button type="button" className="btn-primary h-10 rounded-xl px-5 text-sm font-semibold" onClick={() => setOpen(false)}>完成</button>}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" role="group" aria-label="界面风格列表">
          {appearances.map((item) => {
            const selected = item.id === appearance.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-pressed={selected}
                aria-label={`使用 ${item.name} 风格`}
                onClick={() => onAppearanceChange(item.id)}
                className={`appearance-option ${selected ? "is-selected" : ""} ${item.id === "lumen" ? "sm:col-span-2 sm:grid sm:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)] sm:items-center" : ""}`}
              >
                <AppearancePreview appearance={item} />
                <span className="appearance-option-copy">
                  <span className="flex items-center gap-2">
                    <strong>{item.name}</strong>
                    <span className="appearance-option-origin">{item.origin}</span>
                    {selected ? <span className="appearance-selected-mark"><Check size={12} strokeWidth={2.8} /></span> : null}
                  </span>
                  <span>{item.description}</span>
                </span>
              </button>
            );
          })}
        </div>
      </WorkspaceDialog>
    </>
  );
}
