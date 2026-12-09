"""设置面板的服务层：`SettingsService` + `SettingsServicePort` Protocol。

本模块负责"把工作区设置/LLM provider 持久化并对外暴露安全视图"：
- `SettingsServicePort` 是供 API 路由、Agent 适配层依赖注入的 Port；
- `SettingsService` 是其实现：校验 + 落盘 `settings.toml` / `.env` +
  跑 LiteLLM 连通性测试。
所有写入都走原子写并由 `self._settings_lock` 串行化，避免并发覆盖。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Protocol

import httpx

from backend.video_summary.infrastructure.asr.faster_whisper_models import FasterWhisperModelManager
from backend.video_summary.infrastructure.asr.whisper_cpp_models import WhisperCppModelManager
from backend.video_summary.infrastructure.asr.aliyun_bailian_transcriber import _normalize_dashscope_base_address
from backend.video_summary.infrastructure.rag.rag_models import RAG_RERANKER_REQUIRED_MESSAGE, RagModelManager
from backend.video_summary.infrastructure.config.settings import (
    EnvSettings,
    VALID_ASR_PROVIDERS,
    VALID_CHAPTER_VISUAL_MODES,
    VALID_NOTE_VISUAL_MODES,
    VALID_VISUAL_INPUTS,
    VALID_AUTO_GENERATE_ARTIFACTS,
    VALID_THEMES,
    VALID_TRANSCRIPTION_MODES,
    VALID_ANSWER_DETAIL_LEVELS,
    VALID_LLM_PROVIDERS,
    VALID_REASONING_EFFORTS,
    MAX_VISUAL_INPUT_IMAGES_LIMIT,
    WorkspaceUiSettings,
    apply_runtime_env_overrides,
    load_env_settings,
    load_settings,
    normalize_hf_endpoint,
    normalize_openai_base_url,
    replace_agent_retrieval_embedding_profile_settings,
    replace_agent_retrieval_runtime_settings,
    replace_aliyun_bailian_asr_settings,
    replace_asr_provider,
    replace_agent_context_window_tokens,
    replace_agent_context_answer_detail_level,
    replace_agent_context_reasoning_effort,
    replace_agent_context_talk_custom_prompt,
    replace_deepgram_asr_settings,
    replace_faster_whisper_model_size,
    replace_whisper_cpp_model,
    replace_faster_whisper_transcription_mode,
    replace_transcript_enhancement_enabled,
    replace_chaoxing_import_settings,
    replace_chapter_visual_settings,
    replace_downstream_visual_settings,
    replace_auto_generate_artifacts,
    replace_output_language,
    replace_video_generation_concurrency,
    replace_web_search_enabled,
    replace_workspace_ui_settings,
    save_env_settings,
    save_settings,
)
from backend.video_summary.infrastructure.runtime_capabilities import detect_runtime_capabilities
from backend.shared.llm import LiteLLMCompletionGateway
from backend.shared.llm.output_language import VALID_OUTPUT_LANGUAGES
from backend.shared.llm.base_url import (
    resolve_openai_compatible_api_base_url,
    resolve_openai_model_list_base_url,
)


class SettingsValidationError(ValueError):
    """设置面板输入校验失败时抛出（区别于 `load_settings` 内部的 `ValueError`）。"""


@dataclass(frozen=True)
class ProviderSettings:
    """LLM provider / `.env` 配置的对外只读视图。

    Attributes:
        llm_provider: LLM provider 标识。
        openai_base_url: 归一化后的 OpenAI 兼容 base_url。
        openai_model: 模型名称。
        has_openai_api_key: 是否已配置 API Key（仅布尔，不暴露原文）。
        openai_api_key_masked: 脱敏后的 API Key，前 4 后 4 可见。
        hf_endpoint: HuggingFace 镜像 URL。
    """

    llm_provider: str
    openai_base_url: str
    openai_model: str
    has_openai_api_key: bool
    openai_api_key_masked: str
    hf_endpoint: str


@dataclass(frozen=True)
class WorkspaceSettings:
    """工作区可调配置的对外只读视图。

    Attributes:
        theme: UI 主题（`light` / `dark`）。
        show_takeaways: 是否在工作区显示"关键结论"区。
        transcript_enhancement_enabled: 是否启用 LLM 转写增强。
        asr_model_quality: faster-whisper 模型 ID。
        transcription_mode: 转写模式（`fast` / `balanced` / `accurate`）。
        rag_embedding_device: RAG embedding 计算设备。
        rag_embedding_provider: RAG embedding 提供方。
        rag_embedding_model: RAG embedding 模型名。
        rag_embedding_endpoint: 云端 embeddings 完整请求地址。
        rag_embedding_dimensions: 云端返回向量维度；本地 provider 为 None。
        has_rag_embedding_api_key: 云端 API Key 是否已保存。
        rag_embedding_api_key_masked: 云端 API Key 掩码。
        rag_max_hits: 单次检索返回的最大命中数。
        rag_rerank_enabled: 是否启用 BGE 重排序（受 reranker 模型下载状态影响）。
        window_tokens: LLM 上下文窗口大小。
        answer_detail_level: 答案详细程度。
        reasoning_effort: 推理深度。
        talk_custom_prompt: Agent 自定义问答提示词。
        video_generation_concurrency: 单视频级并发上限。
        chapter_visual_mode: 章节画面策略。
        web_search_enabled: 是否启用 Web 搜索。
        chaoxing_request_delay_seconds: 超星导入普通请求最小间隔。
        chaoxing_init_course_delay_seconds: 超星课程初始化额外等待。
    """

    theme: str
    show_takeaways: bool
    transcript_enhancement_enabled: bool
    asr_provider: str
    asr_model_quality: str
    transcription_mode: str
    asr_cloud_model: str
    asr_base_url: str
    has_asr_api_key: bool
    asr_api_key_masked: str
    rag_embedding_device: str
    rag_embedding_provider: str
    rag_embedding_model: str
    rag_embedding_endpoint: str
    rag_embedding_dimensions: int | None
    has_rag_embedding_api_key: bool
    rag_embedding_api_key_masked: str
    rag_max_hits: int
    rag_rerank_enabled: bool
    window_tokens: int
    answer_detail_level: str
    reasoning_effort: str
    talk_custom_prompt: str
    video_generation_concurrency: int
    chapter_visual_mode: str
    max_visual_input_images: int
    note_visual_mode: str
    ai_summary_multimodal_enabled: bool
    mindmap_visual_input: str
    cards_visual_input: str
    note_max_images: int
    auto_generate_artifacts: tuple[str, ...]
    web_search_enabled: bool
    chaoxing_request_delay_seconds: float
    chaoxing_init_course_delay_seconds: float
    output_language: str = "auto"


@dataclass(frozen=True)
class EmbeddingModelInfo:
    """云端 embedding 模型发现结果（只暴露非敏感元数据）。"""

    id: str
    kind: str
    default_dimensions: int | None
    supported_dimensions: tuple[int, ...]
    owned_by: str


class SettingsServicePort(Protocol):
    """设置服务对外暴露的 Protocol（供 API 路由/其他模块做依赖注入）。

    业务目的：把"读/写工作区设置"与"读/写 LLM provider 设置"封装成单一服务，
    避免上层直接耦合到 `settings.toml` 与 `.env` 的具体 IO。
    """

    def get_workspace_settings(self) -> WorkspaceSettings:
        """返回当前 `settings.toml` 中的工作区可调配置视图。"""
        ...

    def update_workspace_settings(
        self,
        *,
        theme: str,
        show_takeaways: bool,
        transcript_enhancement_enabled: bool,
        asr_model_quality: str,
        transcription_mode: str,
        rag_embedding_device: str,
        rag_max_hits: int,
        rag_rerank_enabled: bool,
        window_tokens: int,
        answer_detail_level: str,
        reasoning_effort: str,
        video_generation_concurrency: int,
        web_search_enabled: bool,
        chapter_visual_mode: str = "screenshots",
        max_visual_input_images: int = 10,
        note_visual_mode: str = "off",
        ai_summary_multimodal_enabled: bool = False,
        mindmap_visual_input: str = "none",
        cards_visual_input: str = "none",
        note_max_images: int = 10,
        auto_generate_artifacts: list[str] | tuple[str, ...] = (),
        asr_provider: str = "faster_whisper",
        asr_cloud_model: str = "paraformer-v2",
        asr_base_url: str = "https://dashscope.aliyuncs.com",
        asr_api_key: str | None = None,
        rag_embedding_provider: str = "fastembed",
        rag_embedding_model: str = "BAAI/bge-small-zh-v1.5",
        rag_embedding_endpoint: str = "",
        rag_embedding_dimensions: int | None = None,
        rag_embedding_api_key: str | None = None,
        talk_custom_prompt: str = "",
        chaoxing_request_delay_seconds: float = 0.2,
        chaoxing_init_course_delay_seconds: float = 0.3,
        output_language: str | None = None,
    ) -> WorkspaceSettings:
        """校验并把新的工作区配置落盘到 `settings.toml`。"""
        ...

    def get_provider_settings(self) -> ProviderSettings:
        """返回当前 `.env` 中的 LLM provider 配置视图（API Key 脱敏）。"""
        ...

    def get_openai_api_key(self) -> str:
        """返回当前 `.env` 中明文保存的 OpenAI API Key（供内部调用 LLM 使用）。"""
        ...

    def get_asr_api_key(self) -> str:
        """返回当前 `.env` 中明文保存的 ASR API Key。"""
        ...

    def test_asr_settings(
        self,
        *,
        asr_provider: str,
        asr_cloud_model: str,
        asr_base_url: str,
        asr_api_key: str | None,
    ) -> str:
        """测试 ASR provider 连接，返回回执文本。"""
        ...

    def test_embedding_settings(
        self,
        *,
        rag_embedding_provider: str,
        rag_embedding_model: str,
        rag_embedding_endpoint: str,
        rag_embedding_dimensions: int | None,
        rag_embedding_api_key: str | None,
    ) -> str:
        """测试云端 Embedding 连接，返回回执文本。"""
        ...

    def list_embedding_models(
        self,
        *,
        rag_embedding_provider: str,
        rag_embedding_endpoint: str,
        rag_embedding_api_key: str | None,
    ) -> list[EmbeddingModelInfo]:
        """探测云端 embeddings 服务暴露的模型及维度。"""
        ...

    def update_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str | None,
        hf_endpoint: str | None,
    ) -> ProviderSettings:
        """校验并把新的 LLM provider 配置落盘到 `.env`。"""
        ...

    def test_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str | None,
        hf_endpoint: str | None,
    ) -> str:
        """用给定 provider 配置走一次 LiteLLM 连接测试，返回回执文本。"""
        ...

    def list_provider_models(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_api_key: str | None,
    ) -> list[str]:
        """通过 LiteLLM 探测当前供应商可用的模型标识。"""
        ...


class SettingsService:
    """设置面板的持久化与连通性测试服务。

    业务目的：把"读 + 改 + 落盘 + 测连接"封装为单一服务，作为 API 路由与
    LangGraph agent 之间的唯一设置入口；通过 `SettingsServicePort` 解耦具体
    存储实现。
    """

    def __init__(
        self,
        *,
        config_path: Path,
        root_dir: Path,
        faster_whisper_model_manager: FasterWhisperModelManager,
        whisper_cpp_model_manager: WhisperCppModelManager | None = None,
        rag_model_manager: RagModelManager | None = None,
    ) -> None:
        """注入 `settings.toml` 路径、项目根目录与 ASR / RAG 模型管理器。

        Args:
            config_path: `settings.toml` 文件路径。
            root_dir: 项目根目录（用于定位 `.env`）。
            faster_whisper_model_manager: 用于校验 asr_model_quality 是否受支持。
            rag_model_manager: 用于检测 reranker 模型是否已下载；为 `None` 时
                视为不强制要求（保留向后兼容）。
        """
        self._config_path = config_path
        self._root_dir = root_dir
        self._faster_whisper_model_manager = faster_whisper_model_manager
        self._whisper_cpp_model_manager = whisper_cpp_model_manager or WhisperCppModelManager(
            root_dir / "data" / "models" / "whisper-cpp"
        )
        self._rag_model_manager = rag_model_manager
        self._settings_lock = Lock()
        self._http_client = httpx.Client()

    def close(self) -> None:
        self._http_client.close()

    def get_workspace_settings(self) -> WorkspaceSettings:
        """把 `settings.toml` 转换为工作区可调配置视图。

        Returns:
            包含主题、转写开关、ASR / RAG / Agent / 外部导入等所有工作区可调
            字段的 `WorkspaceSettings`；`rag_rerank_enabled` 受 reranker 模型
            下载状态影响。
        """
        settings = load_settings(self._config_path, self._root_dir)
        env_settings = load_env_settings(self._root_dir)
        rag_rerank_enabled = settings.agent_retrieval.rerank_enabled and (
            self._rag_model_manager is None or self._rag_model_manager.is_downloaded("reranker")
        )
        return WorkspaceSettings(
            theme=settings.workspace_ui.theme,
            show_takeaways=settings.workspace_ui.show_takeaways,
            transcript_enhancement_enabled=settings.asr.transcript_enhancement_enabled,
            asr_provider=settings.asr.provider,
            asr_model_quality=(
                settings.asr.whisper_cpp.model
                if settings.asr.provider == "whisper_cpp"
                else settings.asr.faster_whisper.model_size
            ),
            transcription_mode=settings.asr.faster_whisper.transcription_mode,
            **self._asr_cloud_view(settings, env_settings),
            rag_embedding_device=settings.agent_retrieval.embedding_device,
            **self._rag_embedding_view(settings.agent_retrieval, env_settings),
            rag_max_hits=settings.agent_retrieval.max_hits,
            rag_rerank_enabled=rag_rerank_enabled,
            window_tokens=settings.agent_context.window_tokens,
            answer_detail_level=settings.agent_context.answer_detail_level,
            reasoning_effort=settings.agent_context.reasoning_effort,
            talk_custom_prompt=settings.agent_context.talk_custom_prompt,
            video_generation_concurrency=settings.generation.video_generation_concurrency,
            chapter_visual_mode=settings.generation.chapter_visual_mode,
            max_visual_input_images=settings.generation.max_visual_input_images,
            note_visual_mode=settings.generation.note_visual_mode,
            ai_summary_multimodal_enabled=settings.generation.ai_summary_multimodal_enabled,
            mindmap_visual_input=settings.generation.mindmap_visual_input,
            cards_visual_input=settings.generation.cards_visual_input,
            note_max_images=settings.generation.note_max_images,
            auto_generate_artifacts=settings.generation.auto_generate_artifacts,
            web_search_enabled=settings.web_search.enabled,
            chaoxing_request_delay_seconds=settings.external_import.chaoxing.request_delay_seconds,
            chaoxing_init_course_delay_seconds=settings.external_import.chaoxing.init_course_delay_seconds,
            output_language=settings.generation.output_language,
        )

    def update_workspace_settings(
        self,
        *,
        theme: str,
        show_takeaways: bool,
        transcript_enhancement_enabled: bool,
        asr_model_quality: str,
        transcription_mode: str,
        rag_embedding_device: str,
        rag_max_hits: int,
        rag_rerank_enabled: bool,
        window_tokens: int,
        answer_detail_level: str,
        reasoning_effort: str,
        video_generation_concurrency: int,
        web_search_enabled: bool,
        chapter_visual_mode: str = "screenshots",
        max_visual_input_images: int = 10,
        note_visual_mode: str = "off",
        ai_summary_multimodal_enabled: bool = False,
        mindmap_visual_input: str = "none",
        cards_visual_input: str = "none",
        note_max_images: int = 10,
        auto_generate_artifacts: list[str] | tuple[str, ...] = (),
        asr_provider: str = "faster_whisper",
        asr_cloud_model: str = "paraformer-v2",
        asr_base_url: str = "https://dashscope.aliyuncs.com",
        asr_api_key: str | None = None,
        rag_embedding_provider: str = "fastembed",
        rag_embedding_model: str = "BAAI/bge-small-zh-v1.5",
        rag_embedding_endpoint: str = "",
        rag_embedding_dimensions: int | None = None,
        rag_embedding_api_key: str | None = None,
        talk_custom_prompt: str = "",
        chaoxing_request_delay_seconds: float = 0.2,
        chaoxing_init_course_delay_seconds: float = 0.3,
        output_language: str | None = None,
    ) -> WorkspaceSettings:
        """校验并把工作区可调配置落盘到 `settings.toml`。

        校验项：主题枚举、ASR 模型是否被 faster-whisper 管理器支持、转写
        模式枚举、若干正整数 / 非负数约束；启用 rerank 但 reranker 未下载时
        拒绝。落盘走 `dataclasses.replace` 派生新 `AppSettings`，最终调用
        `save_settings` 原子写回。

        Args:
            theme: UI 主题。
            show_takeaways: 是否显示关键结论。
            transcript_enhancement_enabled: 是否启用 LLM 转写增强。
            asr_model_quality: faster-whisper 模型 ID。
            transcription_mode: 转写模式。
            rag_embedding_device: RAG embedding 设备。
            rag_embedding_provider: RAG embedding 提供方。
            rag_embedding_model: RAG embedding 模型名。
            rag_embedding_endpoint: 云端 embeddings 完整请求地址。
            rag_embedding_dimensions: 云端向量维度，必须是正整数。
            rag_embedding_api_key: 新云端 API Key；None 表示保留现有值。
            rag_max_hits: 单次检索最大命中数。
            rag_rerank_enabled: 是否启用 BGE rerank。
            window_tokens: LLM 上下文窗口大小。
            answer_detail_level: 答案详细程度。
            reasoning_effort: 推理深度。
            video_generation_concurrency: 单视频级并发上限。
            chapter_visual_mode: 章节画面策略。
            web_search_enabled: 是否启用 Web 搜索。
            talk_custom_prompt: Agent 自定义问答提示词。
            chaoxing_request_delay_seconds: 超星导入普通请求最小间隔。
            chaoxing_init_course_delay_seconds: 超星课程初始化额外等待。

        Returns:
            落盘后的 `WorkspaceSettings` 视图（已归一化字段）。

        Raises:
            SettingsValidationError: 任一字段校验失败。
        """
        if theme not in VALID_THEMES:
            raise SettingsValidationError(f"unsupported theme '{theme}'")
        normalized_asr_provider = asr_provider.strip().lower()
        if normalized_asr_provider not in VALID_ASR_PROVIDERS:
            raise SettingsValidationError(f"unsupported asr provider '{normalized_asr_provider}'")
        capabilities = detect_runtime_capabilities()
        if normalized_asr_provider == "faster_whisper" and not capabilities.faster_whisper_available:
            raise SettingsValidationError(capabilities.unavailable_reason or "本机不支持 faster-whisper。")
        normalized_embedding_device = rag_embedding_device.strip().lower()
        if normalized_embedding_device in {"gpu", "cuda"} and not capabilities.gpu_embedding_available:
            raise SettingsValidationError(capabilities.unavailable_reason or "本机不支持 FastEmbed GPU。")
        normalized_embedding_provider = rag_embedding_provider.strip().lower()
        if normalized_embedding_provider not in {"fastembed", "openai_compatible"}:
            raise SettingsValidationError(
                f"unsupported embedding provider '{normalized_embedding_provider}'"
            )
        normalized_embedding_model = rag_embedding_model.strip()
        if not normalized_embedding_model:
            raise SettingsValidationError("Embedding 模型名称不能为空。")
        normalized_embedding_endpoint = rag_embedding_endpoint.strip()
        if normalized_embedding_provider == "openai_compatible":
            try:
                from backend.video_summary.infrastructure.rag.embedding_endpoint import (
                    normalize_embedding_endpoint,
                )

                normalized_embedding_endpoint = normalize_embedding_endpoint(
                    normalized_embedding_endpoint
                )
            except ValueError as error:
                raise SettingsValidationError(
                    "Embedding API 地址必须是完整的 http:// 或 https:// 地址。"
                ) from error
            if rag_embedding_dimensions is None or rag_embedding_dimensions <= 0:
                raise SettingsValidationError("Embedding 向量维度必须是正整数。")
            resolved_embedding_api_key = self._resolve_embedding_api_key(
                normalized_embedding_provider,
                rag_embedding_api_key,
            )
            if not resolved_embedding_api_key:
                raise SettingsValidationError("请先填写 Embedding API Key。")
        else:
            normalized_embedding_endpoint = ""
            rag_embedding_dimensions = None
        model_manager = (
            self._whisper_cpp_model_manager
            if normalized_asr_provider == "whisper_cpp"
            else self._faster_whisper_model_manager
        )
        if normalized_asr_provider in {"faster_whisper", "whisper_cpp"} and not model_manager.is_supported(asr_model_quality):
            raise SettingsValidationError(f"unsupported asr model '{asr_model_quality}'")
        if asr_base_url and not asr_base_url.strip().startswith(("http://", "https://")):
            raise SettingsValidationError("ASR API 地址必须包含 http:// 或 https://。")
        if not asr_cloud_model.strip():
            raise SettingsValidationError("ASR 云端模型名称不能为空。")
        if transcription_mode not in VALID_TRANSCRIPTION_MODES:
            raise SettingsValidationError(f"unsupported transcription mode '{transcription_mode}'")
        if window_tokens <= 0:
            raise SettingsValidationError("window_tokens 必须是正整数。")
        if answer_detail_level not in VALID_ANSWER_DETAIL_LEVELS:
            raise SettingsValidationError("answer_detail_level 必须是 short、medium 或 long。")
        if reasoning_effort not in VALID_REASONING_EFFORTS:
            raise SettingsValidationError("reasoning_effort 必须是 none、low、medium 或 high。")
        if rag_max_hits <= 0:
            raise SettingsValidationError("rag_max_hits 必须是正整数。")
        if video_generation_concurrency <= 0:
            raise SettingsValidationError("video_generation_concurrency 必须是正整数。")
        if chapter_visual_mode not in VALID_CHAPTER_VISUAL_MODES:
            raise SettingsValidationError("chapter_visual_mode 必须是 off、screenshots 或 multimodal。")
        if not 0 < max_visual_input_images <= MAX_VISUAL_INPUT_IMAGES_LIMIT:
            raise SettingsValidationError(
                f"max_visual_input_images 必须是 1 到 {MAX_VISUAL_INPUT_IMAGES_LIMIT} 的整数。"
            )
        if note_visual_mode not in VALID_NOTE_VISUAL_MODES:
            raise SettingsValidationError("note_visual_mode 必须是 off 或 screenshots。")
        for field_name, value in (
            ("mindmap_visual_input", mindmap_visual_input),
            ("cards_visual_input", cards_visual_input),
        ):
            if value not in VALID_VISUAL_INPUTS:
                raise SettingsValidationError(f"{field_name} 必须是 none、evidence 或 frames。")
        if note_max_images <= 0:
            raise SettingsValidationError("note_max_images 必须是正整数。")
        if any(item not in VALID_AUTO_GENERATE_ARTIFACTS for item in auto_generate_artifacts):
            raise SettingsValidationError("auto_generate_artifacts 含不支持的自动生成项。")
        if output_language is not None and output_language not in VALID_OUTPUT_LANGUAGES:
            raise SettingsValidationError("output_language 必须是 auto、zh 或 en。")
        if chaoxing_request_delay_seconds < 0:
            raise SettingsValidationError("chaoxing_request_delay_seconds 必须是大于等于 0 的数字。")
        if chaoxing_init_course_delay_seconds < 0:
            raise SettingsValidationError("chaoxing_init_course_delay_seconds 必须是大于等于 0 的数字。")
        if (
            rag_rerank_enabled
            and self._rag_model_manager is not None
            and not self._rag_model_manager.is_downloaded("reranker")
        ):
            raise SettingsValidationError(RAG_RERANKER_REQUIRED_MESSAGE)

        with self._settings_lock:
            current_settings = load_settings(self._config_path, self._root_dir)
            next_settings = replace_workspace_ui_settings(
                current_settings,
                WorkspaceUiSettings(
                    theme=theme,
                    show_takeaways=show_takeaways,
                ),
            )
            next_settings = replace_transcript_enhancement_enabled(next_settings, transcript_enhancement_enabled)
            next_settings = replace_asr_provider(next_settings, normalized_asr_provider)
            if normalized_asr_provider == "whisper_cpp":
                next_settings = replace_whisper_cpp_model(next_settings, asr_model_quality)
            elif normalized_asr_provider == "faster_whisper":
                next_settings = replace_faster_whisper_model_size(next_settings, asr_model_quality)
            next_settings = replace_faster_whisper_transcription_mode(next_settings, transcription_mode)
            if normalized_asr_provider == "aliyun_bailian":
                next_settings = replace_aliyun_bailian_asr_settings(
                    next_settings,
                    base_url=asr_base_url,
                    model=asr_cloud_model,
                )
            elif normalized_asr_provider == "deepgram":
                next_settings = replace_deepgram_asr_settings(
                    next_settings,
                    base_url=asr_base_url,
                    model=asr_cloud_model,
                )
            next_settings = replace_agent_retrieval_runtime_settings(
                next_settings,
                embedding_device=rag_embedding_device,
                max_hits=rag_max_hits,
                rerank_enabled=rag_rerank_enabled,
            )
            next_settings = replace_agent_retrieval_embedding_profile_settings(
                next_settings,
                embedding_provider=normalized_embedding_provider,
                embedding_model=normalized_embedding_model,
                embedding_endpoint=normalized_embedding_endpoint,
                embedding_dimensions=rag_embedding_dimensions,
            )
            next_settings = replace_agent_context_window_tokens(next_settings, window_tokens)
            next_settings = replace_agent_context_answer_detail_level(next_settings, answer_detail_level)
            next_settings = replace_agent_context_reasoning_effort(next_settings, reasoning_effort)
            next_settings = replace_agent_context_talk_custom_prompt(next_settings, talk_custom_prompt)
            next_settings = replace_video_generation_concurrency(next_settings, video_generation_concurrency)
            next_settings = replace_chapter_visual_settings(
                next_settings,
                chapter_visual_mode=chapter_visual_mode,
                max_visual_input_images=max_visual_input_images,
            )
            next_settings = replace_downstream_visual_settings(
                next_settings,
                note_visual_mode=note_visual_mode,
                ai_summary_multimodal_enabled=ai_summary_multimodal_enabled,
                mindmap_visual_input=mindmap_visual_input,
                cards_visual_input=cards_visual_input,
                note_max_images=note_max_images,
                note_image_min_gap_seconds=current_settings.generation.note_image_min_gap_seconds,
            )
            next_settings = replace_auto_generate_artifacts(next_settings, list(auto_generate_artifacts))
            if output_language is not None:
                next_settings = replace_output_language(next_settings, output_language)
            next_settings = replace_web_search_enabled(next_settings, web_search_enabled)
            next_settings = replace_chaoxing_import_settings(
                next_settings,
                request_delay_seconds=chaoxing_request_delay_seconds,
                init_course_delay_seconds=chaoxing_init_course_delay_seconds,
            )
            save_settings(self._config_path, next_settings)
            if asr_api_key is not None or (
                normalized_embedding_provider == "openai_compatible"
                and rag_embedding_api_key is not None
            ):
                env_settings = load_env_settings(self._root_dir)
                save_env_settings(
                    self._root_dir,
                    EnvSettings(
                        provider=env_settings.provider,
                        base_url=env_settings.base_url,
                        model=env_settings.model,
                        api_key=env_settings.api_key,
                        hf_endpoint=env_settings.hf_endpoint,
                        dashscope_api_key=(
                            asr_api_key.strip()
                            if normalized_asr_provider == "aliyun_bailian" and asr_api_key is not None
                            else env_settings.dashscope_api_key
                        ),
                        deepgram_api_key=(
                            asr_api_key.strip()
                            if normalized_asr_provider == "deepgram" and asr_api_key is not None
                            else env_settings.deepgram_api_key
                        ),
                        embedding_api_key=(
                            rag_embedding_api_key.strip()
                            if normalized_embedding_provider == "openai_compatible"
                            and rag_embedding_api_key is not None
                            else env_settings.embedding_api_key
                        ),
                    ),
                )
                apply_runtime_env_overrides(self._root_dir)

        env_settings = load_env_settings(self._root_dir)
        final_settings = load_settings(self._config_path, self._root_dir).agent_retrieval
        return WorkspaceSettings(
            theme=theme,
            show_takeaways=show_takeaways,
            transcript_enhancement_enabled=transcript_enhancement_enabled,
            asr_provider=next_settings.asr.provider,
            asr_model_quality=(
                next_settings.asr.whisper_cpp.model
                if next_settings.asr.provider == "whisper_cpp"
                else next_settings.asr.faster_whisper.model_size
            ),
            transcription_mode=transcription_mode,
            **self._asr_cloud_view(next_settings, env_settings),
            rag_embedding_device=next_settings.agent_retrieval.embedding_device,
            **self._rag_embedding_view(final_settings, env_settings),
            rag_max_hits=next_settings.agent_retrieval.max_hits,
            rag_rerank_enabled=next_settings.agent_retrieval.rerank_enabled,
            window_tokens=next_settings.agent_context.window_tokens,
            answer_detail_level=next_settings.agent_context.answer_detail_level,
            reasoning_effort=next_settings.agent_context.reasoning_effort,
            talk_custom_prompt=next_settings.agent_context.talk_custom_prompt,
            video_generation_concurrency=next_settings.generation.video_generation_concurrency,
            chapter_visual_mode=next_settings.generation.chapter_visual_mode,
            max_visual_input_images=next_settings.generation.max_visual_input_images,
            note_visual_mode=next_settings.generation.note_visual_mode,
            ai_summary_multimodal_enabled=next_settings.generation.ai_summary_multimodal_enabled,
            mindmap_visual_input=next_settings.generation.mindmap_visual_input,
            cards_visual_input=next_settings.generation.cards_visual_input,
            note_max_images=next_settings.generation.note_max_images,
            auto_generate_artifacts=next_settings.generation.auto_generate_artifacts,
            web_search_enabled=next_settings.web_search.enabled,
            chaoxing_request_delay_seconds=next_settings.external_import.chaoxing.request_delay_seconds,
            chaoxing_init_course_delay_seconds=next_settings.external_import.chaoxing.init_course_delay_seconds,
            output_language=next_settings.generation.output_language,
        )

    def get_provider_settings(self) -> ProviderSettings:
        """把 `.env` 中的 LLM provider 配置转换为对外视图。

        Returns:
            含 provider / base_url / model / API Key 是否存在 / 脱敏 Key /
            HF 镜像的 `ProviderSettings`。
        """
        env_settings = load_env_settings(self._root_dir)
        return ProviderSettings(
            llm_provider=env_settings.provider,
            openai_base_url=env_settings.base_url,
            openai_model=env_settings.model,
            has_openai_api_key=bool(env_settings.api_key),
            openai_api_key_masked=_mask_api_key(env_settings.api_key),
            hf_endpoint=env_settings.hf_endpoint,
        )

    def get_openai_api_key(self) -> str:
        """读取 `.env` 中明文保存的 OpenAI API Key（供内部 LLM 调用使用）。"""
        return load_env_settings(self._root_dir).api_key

    def get_asr_api_key(self) -> str:
        """读取 `.env` 中明文保存的 ASR API Key。"""
        settings = load_settings(self._config_path, self._root_dir)
        env_settings = load_env_settings(self._root_dir)
        if settings.asr.provider == "deepgram":
            return env_settings.deepgram_api_key
        return env_settings.dashscope_api_key

    def test_asr_settings(
        self,
        *,
        asr_provider: str,
        asr_cloud_model: str,
        asr_base_url: str,
        asr_api_key: str | None,
    ) -> str:
        """测试 ASR provider 连接，不持久化配置、不上传用户音频。"""
        normalized_provider = asr_provider.strip().lower()
        if normalized_provider not in VALID_ASR_PROVIDERS:
            raise SettingsValidationError(f"unsupported asr provider '{normalized_provider}'")
        if normalized_provider == "faster_whisper":
            return "本地 faster-whisper 无需云端连接测试。"
        if normalized_provider == "whisper_cpp":
            return "本地 whisper.cpp 无需云端连接测试。"
        if normalized_provider not in {"aliyun_bailian", "deepgram"}:
            raise SettingsValidationError(f"unsupported asr provider '{normalized_provider}'")

        model = asr_cloud_model.strip()
        if not model:
            raise SettingsValidationError("ASR 云端模型名称不能为空。")
        if normalized_provider == "deepgram":
            api_key = self._resolve_asr_api_key("deepgram", asr_api_key)
            if not api_key:
                raise SettingsValidationError("请先填写 Deepgram ASR API Key。")
            base_address = asr_base_url.strip().rstrip("/")
            if not base_address.startswith(("http://", "https://")):
                raise SettingsValidationError("Deepgram API 地址必须包含 http:// 或 https://。")
            try:
                response = httpx.get(
                    f"{base_address}/v1/auth/token",
                    headers={"Authorization": f"Token {api_key}"},
                    timeout=10.0,
                )
            except httpx.HTTPError as error:
                raise RuntimeError(f"Deepgram ASR 连接失败：{error}") from error
            if response.status_code in {401, 403}:
                raise RuntimeError("Deepgram API Key 无效或无权限，请检查后重试。")
            if response.status_code != 200:
                raise RuntimeError(f"Deepgram ASR 连接失败：HTTP {response.status_code}")
            return "Deepgram ASR 连接正常。"

        base_address = _normalize_dashscope_base_address(asr_base_url)
        api_key = self._resolve_asr_api_key("aliyun_bailian", asr_api_key)
        if not api_key:
            raise SettingsValidationError("请先填写阿里云百炼 ASR API Key。")

        try:
            from dashscope.utils.oss_utils import OssUtils
        except ImportError as error:
            raise RuntimeError("dashscope is not installed.") from error

        try:
            response = OssUtils.get_upload_certificate(
                model=model,
                api_key=api_key,
                base_address=base_address,
            )
        except Exception as error:
            raise RuntimeError(f"阿里云百炼 ASR 连接失败：{error}") from error

        status_code = getattr(response, "status_code", None)
        if status_code != 200:
            code = getattr(response, "code", "") or ""
            message = getattr(response, "message", "") or str(response)
            raise RuntimeError(f"阿里云百炼 ASR 连接失败：{code} {message}".strip())
        return "阿里云百炼 ASR 连接正常。"

    def test_embedding_settings(
        self,
        *,
        rag_embedding_provider: str,
        rag_embedding_model: str,
        rag_embedding_endpoint: str,
        rag_embedding_dimensions: int | None,
        rag_embedding_api_key: str | None,
    ) -> str:
        """用草稿参数发送一条最小 embedding 请求；不落盘任何配置或 Key。"""
        if rag_embedding_provider.strip().lower() == "fastembed":
            return "本地 FastEmbed 已选择；无需云端连接测试。"
        if rag_embedding_provider.strip().lower() != "openai_compatible":
            raise SettingsValidationError(
                f"unsupported embedding provider '{rag_embedding_provider.strip().lower()}'"
            )
        model = rag_embedding_model.strip()
        endpoint = rag_embedding_endpoint.strip()
        if not model:
            raise SettingsValidationError("Embedding 模型名称不能为空。")
        try:
            from backend.video_summary.infrastructure.rag.embedding_endpoint import (
                normalize_embedding_endpoint,
            )

            endpoint = normalize_embedding_endpoint(endpoint)
        except ValueError as error:
            raise SettingsValidationError(
                "Embedding API 地址必须是完整的 http:// 或 https:// 地址。"
            ) from error
        if rag_embedding_dimensions is None or rag_embedding_dimensions <= 0:
            raise SettingsValidationError("Embedding 向量维度必须是正整数。")
        api_key = self._resolve_embedding_api_key("openai_compatible", rag_embedding_api_key)
        if not api_key:
            raise SettingsValidationError("请先填写 Embedding API Key。")
        try:
            from backend.video_summary.infrastructure.rag.agent_memory.api_models import (
                ApiEmbedding,
                ModelApiSettings,
            )

            settings = ModelApiSettings(
                endpoint,
                model,
                api_key,
                timeout_seconds=15,
                dimensions=rag_embedding_dimensions,
            )
            embedding = ApiEmbedding(settings, batch_size=1, client=self._http_client)
            vector = embedding.get_text_embedding("连接测试")
        except ValueError as error:
            raise SettingsValidationError(str(error)) from error
        except Exception as error:
            raise RuntimeError(_embedding_connection_error_message(error)) from error
        if len(vector) != rag_embedding_dimensions:
            raise RuntimeError(
                f"Embedding 服务返回维度不符：预期 {rag_embedding_dimensions}，实际 {len(vector)}。"
            )
        return "云端 Embedding 连接正常。"

    def list_embedding_models(
        self,
        *,
        rag_embedding_provider: str,
        rag_embedding_endpoint: str,
        rag_embedding_api_key: str | None,
    ) -> list[EmbeddingModelInfo]:
        """从 OpenAI-compatible ``/models`` 接口读取 embedding 模型与维度。"""
        provider = rag_embedding_provider.strip().lower()
        if provider == "fastembed":
            raise SettingsValidationError("本地 FastEmbed 无需拉取云端模型。")
        if provider != "openai_compatible":
            raise SettingsValidationError(f"unsupported embedding provider '{provider}'")
        try:
            from backend.video_summary.infrastructure.rag.embedding_endpoint import (
                embedding_models_endpoint,
                normalize_embedding_endpoint,
            )

            endpoint = normalize_embedding_endpoint(rag_embedding_endpoint)
            models_endpoint = embedding_models_endpoint(endpoint)
        except ValueError as error:
            raise SettingsValidationError(
                "Embedding API 地址必须是完整的 http:// 或 https:// 地址。"
            ) from error
        api_key = self._resolve_embedding_api_key("openai_compatible", rag_embedding_api_key)
        if not api_key:
            raise SettingsValidationError("请先填写 Embedding API Key。")

        try:
            response = self._http_client.get(
                models_endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=15,
            )
        except httpx.TimeoutException as error:
            raise RuntimeError("拉取 Embedding 模型列表超时，请检查接口地址和网络连接。") from error
        except httpx.HTTPError as error:
            raise RuntimeError("无法连接 Embedding 模型列表接口，请检查接口地址和网络连接。") from error

        if response.status_code == 401:
            raise RuntimeError("拉取 Embedding 模型失败：API Key 无效或已过期。")
        if response.status_code == 403:
            raise RuntimeError("拉取 Embedding 模型失败：当前 API Key 没有读取模型列表的权限。")
        if response.status_code == 404:
            raise RuntimeError(
                "Embedding 服务不支持 OpenAI 兼容的 /v1/models 接口，请手动填写模型名称和维度。"
            )
        if response.is_error:
            detail = _provider_error_detail(response)
            suffix = f"：{detail}" if detail else f" HTTP {response.status_code}。"
            raise RuntimeError(f"拉取 Embedding 模型失败{suffix}")
        try:
            payload = response.json()
        except ValueError as error:
            raise RuntimeError("Embedding 模型列表返回的不是有效 JSON。") from error
        raw_models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            raise RuntimeError("Embedding 模型列表响应缺少 data 数组。")

        models: list[EmbeddingModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            supported = _positive_int_list(item.get("supported_dimensions"))
            default_dimensions = _positive_int(item.get("default_dimensions"))
            if default_dimensions is None and len(supported) == 1:
                default_dimensions = supported[0]
            models.append(
                EmbeddingModelInfo(
                    id=model_id.strip(),
                    kind=str(item.get("kind") or item.get("type") or "").strip(),
                    default_dimensions=default_dimensions,
                    supported_dimensions=tuple(supported),
                    owned_by=str(item.get("owned_by") or "").strip(),
                )
            )

        embedding_models = _select_embedding_models(models)
        if not embedding_models:
            raise RuntimeError("未在模型列表中找到 embedding 模型。")
        return embedding_models

    def update_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str | None,
        hf_endpoint: str | None,
    ) -> ProviderSettings:
        """校验并把新的 LLM provider 配置落盘到 `.env`。

        Args:
            llm_provider: LLM provider 标识，兼容接口使用 `openai`。
            openai_base_url: OpenAI 兼容 base_url。
            openai_model: 模型名称。
            openai_api_key: 新 API Key；为 `None` 时保留 `.env` 现有值。
            hf_endpoint: HuggingFace 镜像 URL；为 `None` 时按空字符串处理。

        Returns:
            归一化后的 `ProviderSettings`（含脱敏 API Key）。

        Raises:
            SettingsValidationError: provider 非法 / base_url 缺协议头 / model 为空。
        """
        provider_settings = self._validate_provider_settings(
            llm_provider=llm_provider,
            openai_base_url=openai_base_url,
            openai_model=openai_model,
            openai_api_key=openai_api_key,
            hf_endpoint=hf_endpoint,
        )
        with self._settings_lock:
            self._save_provider_settings(
                llm_provider=provider_settings.llm_provider,
                openai_base_url=provider_settings.openai_base_url,
                openai_model=provider_settings.openai_model,
                openai_api_key=self._resolve_openai_api_key(openai_api_key),
                hf_endpoint=provider_settings.hf_endpoint,
            )
        return provider_settings

    def test_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str | None,
        hf_endpoint: str | None,
    ) -> str:
        """用给定 provider 配置走一次 LiteLLM 连接测试。

        Args:
            llm_provider: LLM provider 标识。
            openai_base_url: OpenAI 兼容 base_url。
            openai_model: 模型名称。
            openai_api_key: 候选 API Key；为 `None` 时使用 `.env` 现有值。
            hf_endpoint: HuggingFace 镜像 URL；为 `None` 时按空字符串处理。

        Returns:
            模型回执文本（网关为空时返回 `"ok"`）。

        Raises:
            SettingsValidationError: provider 非法 / base_url 缺协议头 / model 为空。
            RuntimeError: 模型超时（包装为"模型超时"）。
        """
        provider_settings = self._validate_provider_settings(
            llm_provider=llm_provider,
            openai_base_url=openai_base_url,
            openai_model=openai_model,
            openai_api_key=openai_api_key,
            hf_endpoint=hf_endpoint,
        )
        gateway = LiteLLMCompletionGateway(
            provider=provider_settings.llm_provider,
            base_url=provider_settings.openai_base_url,
            model=provider_settings.openai_model,
            api_key=self._resolve_openai_api_key(openai_api_key),
            reasoning_effort=load_settings(self._config_path, self._root_dir).agent_context.reasoning_effort,
        )
        try:
            response = gateway.test_connection()
        except Exception as error:
            if _is_model_timeout(error):
                raise RuntimeError("模型超时") from error
            raise
        return response or "ok"

    def list_provider_models(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_api_key: str | None,
    ) -> list[str]:
        """通过 LiteLLM 的 provider endpoint 探测模型列表，不持久化配置。"""
        provider_settings = self._validate_provider_settings(
            llm_provider=llm_provider,
            openai_base_url=openai_base_url,
            openai_model="model-discovery",
            openai_api_key=openai_api_key,
            hf_endpoint=None,
        )
        try:
            from litellm import get_valid_models
            from litellm.types.router import LiteLLM_Params
        except ImportError as error:
            raise RuntimeError("缺少 litellm 依赖，无法探测模型。") from error

        api_key = self._resolve_openai_api_key(openai_api_key)
        models = get_valid_models(
            check_provider_endpoint=True,
            custom_llm_provider=provider_settings.llm_provider,
            litellm_params=LiteLLM_Params(
                model="model-discovery",
                custom_llm_provider=provider_settings.llm_provider,
                api_base=_provider_model_list_api_base(
                    provider_settings.llm_provider,
                    provider_settings.openai_base_url,
                ) or None,
                api_key=api_key,
                timeout=15,
            ),
        )
        unique_models = sorted({model.strip() for model in models if isinstance(model, str) and model.strip()})
        if not unique_models:
            if provider_settings.llm_provider == "openai":
                _raise_openai_model_list_error(provider_settings.openai_base_url, api_key)
            raise RuntimeError("未探测到可用模型，请检查接口地址、API Key 和供应商协议。")
        return unique_models

    def _save_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str,
        hf_endpoint: str,
    ) -> None:
        """把 LLM provider 配置封装为 `EnvSettings` 并落盘到 `.env`（原子写）。"""
        env_settings = load_env_settings(self._root_dir)
        save_env_settings(
            self._root_dir,
            EnvSettings(
                provider=llm_provider,
                base_url=openai_base_url,
                model=openai_model,
                api_key=openai_api_key,
                hf_endpoint=hf_endpoint,
                dashscope_api_key=env_settings.dashscope_api_key,
                deepgram_api_key=env_settings.deepgram_api_key,
                embedding_api_key=env_settings.embedding_api_key,
            ),
        )
        apply_runtime_env_overrides(self._root_dir)

    def _validate_provider_settings(
        self,
        *,
        llm_provider: str,
        openai_base_url: str,
        openai_model: str,
        openai_api_key: str | None,
        hf_endpoint: str | None,
    ) -> ProviderSettings:
        """归一化并校验 LLM provider 配置，返回可对外暴露的 `ProviderSettings`。

        校验项：provider 枚举、base_url 必须以
        `http://` 或 `https://` 开头（允许空字符串）、model 不能为空。`api_key`
        用于派生 `has_openai_api_key` / `openai_api_key_masked`，原文不出现在
        返回值中。

        Args:
            llm_provider: LLM provider 标识。
            openai_base_url: OpenAI 兼容 base_url（允许空字符串）。
            openai_model: 模型名称。
            openai_api_key: 候选 API Key；为 `None` 时回落到 `.env` 现有值。
            hf_endpoint: HuggingFace 镜像 URL；为 `None` 时按空字符串处理。

        Returns:
            归一化后的 `ProviderSettings`（API Key 脱敏）。

        Raises:
            SettingsValidationError: provider 非法 / base_url 缺协议头 / model 为空 /
                HF 镜像地址不是站点根地址。
        """
        normalized_provider = llm_provider.strip()
        normalized_base_url = openai_base_url.strip()
        normalized_model = openai_model.strip()

        if normalized_provider not in VALID_LLM_PROVIDERS:
            raise SettingsValidationError(
                f"unsupported llm provider '{normalized_provider}'"
            )
        if normalized_base_url and not normalized_base_url.startswith(("http://", "https://")):
            raise SettingsValidationError(
                "模型接口地址必须包含 http:// 或 https://。"
            )
        if not normalized_model:
            raise SettingsValidationError("模型名称不能为空。")
        try:
            normalized_hf_endpoint = normalize_hf_endpoint(hf_endpoint or "")
        except ValueError as error:
            raise SettingsValidationError(str(error)) from error

        return ProviderSettings(
            llm_provider=normalized_provider,
            openai_base_url=normalize_openai_base_url(normalized_base_url),
            openai_model=normalized_model,
            has_openai_api_key=bool(self._resolve_openai_api_key(openai_api_key)),
            openai_api_key_masked=_mask_api_key(self._resolve_openai_api_key(openai_api_key)),
            hf_endpoint=normalized_hf_endpoint,
        )

    def _resolve_openai_api_key(self, openai_api_key: str | None) -> str:
        """解析"本次传入"的 API Key：`None` 时回落到 `.env` 现有值，其他值做 strip。"""
        if openai_api_key is None:
            return load_env_settings(self._root_dir).api_key
        return openai_api_key.strip()

    def _resolve_asr_api_key(self, provider: str, asr_api_key: str | None) -> str:
        env_settings = load_env_settings(self._root_dir)
        if asr_api_key is not None:
            return asr_api_key.strip()
        return env_settings.deepgram_api_key if provider == "deepgram" else env_settings.dashscope_api_key

    def _resolve_embedding_api_key(self, provider: str, embedding_api_key: str | None) -> str:
        if embedding_api_key is not None:
            return embedding_api_key.strip()
        if provider == "openai_compatible":
            return load_env_settings(self._root_dir).embedding_api_key
        return ""

    def _asr_cloud_view(self, settings: AppSettings, env_settings: EnvSettings) -> dict[str, object]:
        if settings.asr.provider == "deepgram":
            return {
                "asr_cloud_model": settings.asr.deepgram.model,
                "asr_base_url": settings.asr.deepgram.base_url,
                "has_asr_api_key": bool(env_settings.deepgram_api_key),
                "asr_api_key_masked": _mask_api_key(env_settings.deepgram_api_key),
            }
        return {
            "asr_cloud_model": settings.asr.aliyun_bailian.model,
            "asr_base_url": settings.asr.aliyun_bailian.base_url,
            "has_asr_api_key": bool(env_settings.dashscope_api_key),
            "asr_api_key_masked": _mask_api_key(env_settings.dashscope_api_key),
        }

    def _rag_embedding_view(self, settings, env_settings: EnvSettings) -> dict[str, object]:
        return {
            "rag_embedding_provider": settings.embedding_provider,
            "rag_embedding_model": settings.embedding_model,
            "rag_embedding_endpoint": settings.embedding_endpoint,
            "rag_embedding_dimensions": settings.embedding_dimensions,
            "has_rag_embedding_api_key": bool(env_settings.embedding_api_key),
            "rag_embedding_api_key_masked": _mask_api_key(env_settings.embedding_api_key),
        }


def _provider_model_list_api_base(provider: str, base_url: str) -> str:
    """返回 LiteLLM provider 模型发现所需的 API base。"""
    if provider in {"openai", "litellm_proxy"}:
        return resolve_openai_model_list_base_url(base_url)
    return base_url


def _raise_openai_model_list_error(base_url: str, api_key: str) -> None:
    """在 LiteLLM 返回空列表时保留 OpenAI 模型列表接口的实际失败原因。"""
    endpoint = f"{resolve_openai_compatible_api_base_url(base_url).rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(endpoint, headers=headers, timeout=15)
    except httpx.TimeoutException as error:
        raise RuntimeError("模型列表请求超时，请检查接口地址和网络连接。") from error
    except httpx.HTTPError as error:
        raise RuntimeError("无法连接模型列表接口，请检查接口地址和网络连接。") from error

    if response.status_code == 401:
        message = "模型列表认证失败：请填写有效的 API Key。" if not api_key else "模型列表认证失败：API Key 无效或已过期。"
        raise RuntimeError(message)
    if response.status_code == 403:
        raise RuntimeError("模型列表访问被拒绝：当前 API Key 没有读取模型列表的权限。")
    if response.status_code == 404:
        raise RuntimeError("模型服务不支持 OpenAI 兼容的 /v1/models 接口，请手动填写模型名称。")
    if response.is_error:
        raise RuntimeError(f"模型列表接口返回 HTTP {response.status_code}。")


def _mask_api_key(api_key: str) -> str:
    """把 API Key 脱敏：长度 ≤ 8 全部 `*`，否则保留前 4 后 4 + 中间 `*`；空串返回空串。"""
    normalized = api_key.strip()
    if not normalized:
        return ""
    if len(normalized) <= 8:
        return "*" * len(normalized)
    return f"{normalized[:4]}{'*' * max(4, len(normalized) - 8)}{normalized[-4:]}"


def _provider_error_detail(response: httpx.Response) -> str:
    """Extract a short provider error message without leaking credentials."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:200]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()[:200]
        if isinstance(error, str) and error.strip():
            return error.strip()[:200]
        for key in ("message", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    return ""


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return int(value)
    return None


def _positive_int_list(value: object) -> list[int]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[int] = []
    for item in value:
        parsed = _positive_int(item)
        if parsed is not None and parsed not in result:
            result.append(parsed)
    return result


def _looks_like_embedding_model_id(model_id: str) -> bool:
    normalized = model_id.lower()
    return any(
        marker in normalized
        for marker in (
            "embed",
            "bge",
            "m3",
            "e5",
            "gte",
            "jina",
            "voyage",
            "nomic",
            "mxbai",
            "arctic-embed",
        )
    )


def _select_embedding_models(models: list[EmbeddingModelInfo]) -> list[EmbeddingModelInfo]:
    """Prefer explicit ``kind=embedding``; otherwise use id heuristics."""
    if any(model.kind for model in models):
        return [
            model
            for model in models
            if "embed" in model.kind.lower()
            or (not model.kind and _looks_like_embedding_model_id(model.id))
        ]
    selected = [model for model in models if _looks_like_embedding_model_id(model.id)]
    return selected or models


def _is_model_timeout(error: Exception) -> bool:
    """判断异常是否表示"模型超时"：匹配 `TimeoutError` 或 message 中含 `timeout` / `timed out`。"""
    if isinstance(error, TimeoutError):
        return True
    message = str(error).lower()
    return "timeout" in message or "timed out" in message


def _embedding_connection_error_message(error: BaseException) -> str:
    code = getattr(error, "code", "")
    if code in {"provider_unavailable", "provider_rate_limited"}:
        if code == "provider_rate_limited":
            return "云端 Embedding 服务限流，请稍后重试或降低 embedding_batch_size。"
        return "云端 Embedding 服务暂时无法连接或请求超时，请检查网络和接口地址后重试。"
    if code == "provider_request_rejected":
        return "云端 Embedding 认证失败或拒绝请求，请检查 API Key、模型名称和接口权限。"
    if code == "provider_invalid_embedding":
        return "云端 Embedding 返回格式、向量维度或数量不符，请确认接口为 OpenAI-compatible /v1/embeddings。"
    if code == "provider_invalid_response":
        return "云端 Embedding 返回格式无效，请确认接口地址为完整的 /v1/embeddings URL。"
    message = str(error)
    if "timeout" in message.lower() or "timed out" in message.lower():
        return "云端 Embedding 连接测试超时，请检查网络和接口地址。"
    return f"云端 Embedding 连接测试失败：{message}"
