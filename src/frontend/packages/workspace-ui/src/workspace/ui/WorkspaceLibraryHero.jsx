import { useState } from "react";
import { ArrowRight, ArrowUpRight, FileAudio, Link2, Plus, Upload } from "lucide-react";
import { motion } from "framer-motion";
import { blurVariant } from "../../lib/animations";

const LINK_PLACEHOLDER = "粘贴 B站、YouTube 或抖音链接";

function LinkImport({ onStart, onUpload, hint }) {
  const [url, setUrl] = useState("");
  const submit = (event) => {
    event.preventDefault();
    if (!url.trim()) return;
    onStart(url.trim());
    setUrl("");
  };
  return (
    <>
      <form onSubmit={submit} className="library-import-form">
        <div className="library-import-field">
          <Link2 size={17} aria-hidden="true" />
          <input
            type="text"
            inputMode="url"
            autoComplete="off"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            placeholder={LINK_PLACEHOLDER}
            aria-label="视频链接"
          />
          {onUpload ? (
            <button type="button" onClick={onUpload} aria-label="上传本地视频或音频" title="上传本地视频或音频">
              <Upload size={17} />
            </button>
          ) : null}
        </div>
        <button type="submit" disabled={!url.trim()} className="library-import-submit">
          导入 <ArrowRight size={16} />
        </button>
      </form>
      {hint ? <p className="mt-3 text-xs leading-relaxed text-faint">{hint}</p> : null}
    </>
  );
}

export function WorkspaceLibraryHero({ empty, linkStart, onAddSeries, onboardingExtra, seriesCount, videoCount }) {
  if (!empty) {
    return (
      <motion.section variants={blurVariant} className="library-overview">
        <div className="library-overview-title">
          <p>个人工作区</p>
          <div>
            <h1>资料库</h1>
            <span>{seriesCount} 个系列 · {videoCount} 段内容</span>
          </div>
        </div>
        <div className="library-overview-actions">
          {linkStart ? (
            <LinkImport onStart={linkStart.onStart} onUpload={linkStart.onUpload} hint={linkStart.hint} />
          ) : (
            <button type="button" onClick={onAddSeries} className="library-new-summary">
              <Plus size={16} />
              <span>新建总结</span>
              <ArrowUpRight size={15} />
            </button>
          )}
        </div>
      </motion.section>
    );
  }

  return (
    <>
      <motion.section variants={blurVariant} className="library-welcome">
        <div className="library-welcome-copy">
          <p className="library-welcome-kicker">从第一段内容开始</p>
          <h1>把视频读成笔记。</h1>
          <p>导入视频或音频，获得可检索的摘要、章节和原文出处。</p>
          <ul>
            <li>章节与重点</li>
            <li>原文定位</li>
            <li>内容问答</li>
          </ul>
        </div>
        <div className="library-welcome-import">
          <div className="library-welcome-import-heading">
            <strong>内容来源</strong>
            <span>{linkStart ? "粘贴链接，或上传本地媒体" : "视频、音频或系列合集"}</span>
          </div>
          {linkStart ? (
            <LinkImport onStart={linkStart.onStart} onUpload={linkStart.onUpload} hint={linkStart.hint} />
          ) : (
            <button type="button" onClick={onAddSeries} className="library-add-button">
              <span className="library-add-icon"><Plus size={19} /></span>
              <span><strong>新建总结</strong><small>B站、YouTube、抖音或本地文件</small></span>
              <ArrowUpRight size={18} />
            </button>
          )}
          <div className="library-import-footnote">
            <span><FileAudio size={13} /> 支持单个视频、音频与系列合集</span>
          </div>
        </div>
      </motion.section>
      {onboardingExtra ? (
        <motion.section variants={blurVariant} className="library-examples-section">
          <div className="library-section-kicker"><span>精选示例</span><p>打开一份已经整理好的内容，看看总结、章节和知识卡片。</p></div>
          {onboardingExtra}
        </motion.section>
      ) : null}
    </>
  );
}
