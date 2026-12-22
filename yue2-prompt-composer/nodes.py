"""ComfyUI node: turn a song idea into YuE2 style + lyrics via a local GGUF LLM."""
from __future__ import annotations

import base64
import copy
import gc
import importlib.util
import io
import json
import logging
import re
import shlex
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import composer
from . import ace_lrc
from . import strata_runtime
from .ace_cover_audio import (
    build_plan,
    compose_caption,
    parse_abc_header,
    structure_hint,
)
from .llama_runtime import (
    ACE_MODEL_ALIAS,
    DEFAULT_LLM,
    DEFAULT_MMPROJ,
    JSON_GRAMMAR_ACE_CAPTION,
    NO_VISION,
    model_options,
    normalize_llama_params,
    release_resources,
    resolve_model,
)

LOGGER = logging.getLogger("ComfyUI.YuE2PromptComposer")
ACE_LOGGER = logging.getLogger("ComfyUI.AceMusicPromptComposer")
ACE_DEBUG_LOG = Path(__file__).with_name("ace_prompt_debug.log")


def _default_llm_backend() -> str:
    """按本机环境选择默认 LLM 后端：有外部 llama-server 用外部，否则用内嵌，都没有则外部（给出清晰报错）。"""
    try:
        from .llama_runtime import _runtime_spec

        _runtime_spec()
        return strata_runtime.BACKEND_SERVER
    except Exception:  # noqa: BLE001 - 缺 llama-server 运行时属正常情况
        pass
    try:
        if importlib.util.find_spec("llama_cpp") is not None:
            return strata_runtime.BACKEND_EMBEDDED
    except Exception:  # noqa: BLE001
        pass
    return strata_runtime.BACKEND_SERVER


def _strata_backend_inputs() -> dict:
    """LLM 后端相关输入项，YuE2/ACE 共用。"""
    return {
        "LLM后端": (
            list(strata_runtime.BACKENDS),
            {
                "default": _default_llm_backend(),
                "tooltip": "三选一：『ComfyUI 内嵌（llama-cpp-python）』在 ComfyUI 进程内加载 GGUF（需已安装 "
                "llama-cpp-python）；『外部 llama.cpp（llama-server.exe）』启动独立 llama-server 进程（原行为，"
                "找到外部 llama-server 时的默认）；『Qwen4 Strata（本机便携版）』改用本机便携版 Qwen4 服务"
                "（按需自动启动、用后卸载）。默认按本机环境自动选择（有外部 llama-server 用外部，否则有 "
                "llama-cpp-python 用内嵌）。选 Qwen4 Strata 时忽略 llm_model/vision_model/llama参数。",
            },
        ),
        "Strata工具包目录": (
            "STRING",
            {
                "default": strata_runtime.DEFAULT_TOOLKIT,
                "multiline": False,
                "tooltip": "Qwen4 便携版根目录（内含 core\\Launcher.ps1；新版 Qwen4-Universal-Portable 支持多模型）。",
            },
        ),
        "Strata模型": (
            strata_runtime.model_options(),
            {
                "default": strata_runtime.default_model(),
                "tooltip": "便携版要加载的模型（来自 config\\models.json）。切换模型/档位时节点会自动停旧服务再启新服务；"
                "『跟随便携版默认』按 launcher.settings.json 的 last_model/default_model 选择。",
            },
        ),
        "Strata启动档位": (
            strata_runtime.tier_options(),
            {
                "default": strata_runtime.default_tier(),
                "tooltip": "默认 64k-df2（64K · DFlash2）。档位来自便携版 config\\models.json，"
                "可选『跟随便携版默认』；部分档位（如 64k-df2/256k-df2）在便携包中标记为实验/未实测。",
            },
        ),
        "Strata自动启动": (
            "BOOLEAN",
            {"default": True, "tooltip": "服务未运行时自动调用便携版启动器（start -ProfileId）。"},
        ),
        "Strata用后卸载": (
            "BOOLEAN",
            {"default": True, "tooltip": "请求结束后调用 /unload 卸载引擎，释放显存/内存，下次请求自动重载。"},
        ),
    }


def _acquire_strata(toolkit_dir, *, profile, alias, auto_start, unload_after, model=None, progress=None):
    """构建并启动一次 Strata 会话（启动失败时尝试释放）。"""
    server = strata_runtime.StrataServer(
        toolkit_dir,
        model=model,
        profile=profile,
        alias=alias,
        auto_start=auto_start,
        unload_after=unload_after,
        progress=progress,
    )
    try:
        return server.start()
    except Exception:
        try:
            server.release()
        except Exception:  # noqa: BLE001
            pass
        raise


def _debug_ace_output(raw: str) -> None:
    """Persist the LLM's raw output so empty/invalid lyrics can be diagnosed."""
    try:
        with ACE_DEBUG_LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
            handle.write(raw[:8000])
            handle.write("\n")
    except OSError:
        pass


def _image_to_data_url(image, max_edge: int = 1024) -> str:
    """First image of the batch -> JPEG data URL for the multimodal projector."""
    frame = image[0, ..., :3].detach().cpu().numpy()
    pixels = np.clip(frame * 255.0, 0, 255).astype(np.uint8)
    pil = Image.fromarray(pixels, mode="RGB")
    pil.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    pil.save(buffer, format="JPEG", quality=88, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


class YuE2PromptComposer:
    """从一句总体思路生成 YuE2 的『音乐描述』与『歌词』。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "总体思路": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "tooltip": "用一两句话描述你想要的歌：主题、情绪、风格、场景、演唱语言等。",
                    },
                ),
                "制作类型": (
                    composer.VALID_TYPES,
                    {
                        "default": "文生音乐",
                        "tooltip": "与 YuE2MusicCreate 的制作类型一致：文生音乐/音乐翻唱/ABC曲谱/纯音乐。",
                    },
                ),
                "歌词语言": (
                    composer.VALID_LANGUAGES,
                    {"default": "跟随思路"},
                ),
                "llm_model": (
                    model_options(False),
                    {
                        "default": DEFAULT_LLM if DEFAULT_LLM in model_options(False) else model_options(False)[0],
                        "tooltip": "来自 ComfyUI 全局 LLM 注册表（与 Qwen 提示词优化器一致）及已配置目录。要用任意路径的模型，请在下方『自定义模型路径』填绝对路径。",
                    },
                ),
                "vision_model": (
                    [NO_VISION] + model_options(True),
                    {
                        "default": DEFAULT_MMPROJ if DEFAULT_MMPROJ in model_options(True) else NO_VISION,
                        "tooltip": "接入参考图片时必须选一个 mmproj；不接图选 none 走纯文本。",
                    },
                ),
                "目标时长秒": (
                    "INT",
                    {"default": 180, "min": 20, "max": 900, "step": 10},
                ),
                "seed": (
                    "INT",
                    {"default": 0, "min": 0, "max": 0xFFFFFFFFFFFFFFFF, "control_after_generate": True},
                ),
                "max_tokens": (
                    "INT",
                    {"default": 4096, "min": 256, "max": 16384, "step": 128, "advanced": True,
                     "tooltip": "思考型模型(Qwen3.x/DeepSeek-R1 等)建议 4096+；节点已用 JSON 语法约束输出，2048 通常也够，但留大更保险。"},
                ),
                "temperature": (
                    "FLOAT",
                    {"default": 0.35, "min": 0.0, "max": 2.0, "step": 0.05, "advanced": True},
                ),
                "n_gpu_layers": (
                    "INT",
                    {
                        "default": -1,
                        "min": -1,
                        "max": 999,
                        "step": 1,
                        "advanced": True,
                        "tooltip": "-1=全部层进显存；显存不足时改小（如 20）让部分层走 CPU。",
                    },
                ),
                "重试次数": (
                    "INT",
                    {"default": 1, "min": 0, "max": 3, "step": 1, "advanced": True},
                ),
            },
            "optional": {
                "llama参数": (
                    "LLAMA_PARAMS",
                    {"tooltip": "可选。连『YuE2 LLAMA参数』节点设置上下文/线程/显存等；不接则用全部默认值。"},
                ),
                "参考图片": (
                    "IMAGE",
                    {"tooltip": "可选。接一张图作为风格/氛围参考；需指定 vision_model。"},
                ),
                "自定义LLM路径": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "LLM 的 GGUF 绝对路径，填了就优先用它，忽略上面的 llm_model 下拉。空=用下拉选择。",
                    },
                ),
                "自定义视觉模型路径": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "mmproj 的 GGUF 绝对路径，填了就优先用它，忽略上面的 vision_model 下拉。空=用下拉选择。不接图可留空。",
                    },
                ),
                **_strata_backend_inputs(),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "FLOAT")
    RETURN_NAMES = ("音乐描述", "歌词", "时长")
    FUNCTION = "compose"
    CATEGORY = "yue2 tools"
    DESCRIPTION = (
        "输入歌曲总体思路，用本地 GGUF 大模型按 YuE2 四种制作类型的模板，"
        "生成符合格式的『风格』(英文) 与『歌词』(中/英可选)，直接连到 YuE2MusicCreate。"
        "第三路『时长』回传目标时长(秒, FLOAT)，可连到 YuE2GenerateMusic.max_duration / EmptyYuE2LatentAudio.seconds。"
        "出完立刻卸载 LLM 释放显存。"
    )

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # Always re-run: output depends on local model state and retries.
        return float("nan")

    def compose(
        self,
        总体思路,
        制作类型,
        歌词语言,
        llm_model,
        vision_model,
        目标时长秒,
        seed,
        max_tokens,
        temperature,
        n_gpu_layers,
        重试次数,
        llama参数=None,
        参考图片=None,
        自定义LLM路径="",
        自定义视觉模型路径="",
        LLM后端=_default_llm_backend(),
        Strata工具包目录="",
        Strata模型=strata_runtime.default_model(),
        Strata启动档位=strata_runtime.DEFAULT_PROFILE,
        Strata自动启动=True,
        Strata用后卸载=True,
    ):
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")

        use_strata = strata_runtime.is_strata_backend(LLM后端)
        llama_backend_mode = strata_runtime.llama_backend_mode(LLM后端)
        has_image = 参考图片 is not None
        if use_strata:
            model_path = None
            projector_path = None
            llama_params = None
        else:
            # Custom absolute paths take priority over the dropdown selection.
            model_path = resolve_model(str(自定义LLM路径).strip() or llm_model)
            if vision_model == NO_VISION and not str(自定义视觉模型路径).strip():
                projector_path = None
            else:
                projector_path = resolve_model(str(自定义视觉模型路径).strip() or vision_model)
            if has_image and projector_path is None:
                raise ValueError("接了参考图片，但没有选择/填写视觉模型(mmproj)")

            # Build launch-parameter dict from the LLAMA_PARAMS node (or defaults).
            llama_params = normalize_llama_params(llama参数)

        system_prompt = composer.build_system_prompt(制作类型, 歌词语言)
        user_prompt = composer.build_user_prompt(idea, 制作类型, int(目标时长秒))

        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        user_content = [{"type": "text", "text": user_prompt}]
        if has_image:
            user_content.append(
                {
                    "type": "text",
                    "text": "<Picture 1>：这张图的氛围/色彩/场景可作为风格与歌词的创意参考。",
                }
            )
            user_content.append(
                {"type": "image_url", "image_url": {"url": _image_to_data_url(参考图片), "detail": "auto"}}
            )
        messages.append({"role": "user", "content": user_content})

        server = None
        last_error: Exception | None = None
        last_raw = ""
        try:
            if use_strata:
                server = _acquire_strata(
                    Strata工具包目录,
                    model=Strata模型,
                    profile=Strata启动档位,
                    alias="yue2-composer",
                    auto_start=bool(Strata自动启动),
                    unload_after=bool(Strata用后卸载),
                )
            else:
                server = self._acquire(
                    model_path,
                    projector_path,
                    n_gpu_layers,
                    llama_params,
                    backend_mode=llama_backend_mode,
                )
            for attempt in range(int(重试次数) + 1):
                temp = temperature if attempt == 0 else min(1.0, temperature + 0.15)
                try:
                    text, _usage = server.chat(
                        messages,
                        seed=int(seed) + attempt,
                        max_tokens=int(max_tokens),
                        temperature=temp,
                    )
                    last_raw = text
                    LOGGER.info("[YuE2提示词] 模型原始输出(第%d次):\n%s", attempt + 1, text[:2000])
                    style, lyrics = composer.parse_and_validate(text, 制作类型)
                    return (style, lyrics, float(目标时长秒))
                except Exception as exc:  # noqa: BLE001 - retry on any parse/validate error
                    last_error = exc
            snippet = last_raw[:500].replace("\n", "\\n") if last_raw else "<空>"
            raise RuntimeError(
                f"生成风格/歌词失败（重试 {重试次数} 次后）：{last_error}。"
                f"模型原始输出片段：{snippet}"
            )
        finally:
            # CRITICAL: release the LLM before YuE2 allocates VRAM on the 12GB card.
            if use_strata and server is not None:
                server.release()
            else:
                release_resources()

    @staticmethod
    def _acquire(
        model_path,
        projector_path,
        n_gpu_layers,
        llama_params,
        alias=None,
        progress=None,
        backend_mode="auto",
    ):
        from .llama_runtime import MANAGER

        kwargs = {
            "model": model_path,
            "mmproj": projector_path,
            "n_gpu_layers": int(n_gpu_layers),
            "params": llama_params,
            "backend_mode": backend_mode,
        }
        if alias is not None:
            kwargs["alias"] = alias
        if progress is not None:
            kwargs["progress"] = progress
        return MANAGER.acquire(**kwargs)


class AceMusicPromptComposer:
    """从总体思路生成 ACE Music V1 Flash 的 Caption + Lyrics + 时长。"""

    @classmethod
    def INPUT_TYPES(cls):
        # Start from the YuE2 schema so all shared LLM controls stay in sync.
        schema = copy.deepcopy(YuE2PromptComposer.INPUT_TYPES())
        required = schema["required"]
        required["总体思路"] = (
            "STRING",
            {
                "multiline": True,
                "default": "",
                "tooltip": (
                    "描述歌曲的风格、情绪、场景、演唱语言等声音气质（决定 Caption）。"
                    "具体要表达的内容/故事请写在下面独立的『主题思想』里。"
                ),
            },
        )
        required["制作类型"] = (
            composer.ACE_VALID_TYPES,
            {
                "default": "歌曲创作",
                "tooltip": (
                    "ACE 基础生成支持的类型：歌曲创作/纯音乐/翻唱。"
                    "歌曲创作始终输出带 ACE 结构标签的完整歌词（有参考结构则按参考结构，无结构则按 ACE 模板自拟）；"
                    "翻唱有参考结构则按参考结构输出标签化歌词，无参考结构则输出无标签纯歌词；"
                    "纯音乐不生成歌词，只生成英文器乐 Caption，Lyrics 固定为空字符串。"
                    "翻唱只生成风格与对齐歌词，abc/plan 由外部转谱节点提供。"
                ),
            },
        )
        required["歌词语言"] = (
            composer.ACE_VALID_LANGUAGES,
            {
                "default": "跟随思路",
                "tooltip": "ACE 没有独立语言输入：选择后会把语言写进 Caption，并约束 Lyrics；跟随思路则按总体思路决定。",
            },
        )
        required["目标时长秒"] = (
            "INT",
            {"default": 180, "min": 10, "max": 600, "step": 10,
             "tooltip": "ACE 的最大时长为 600 秒；不要直接设成 600，模型可能停不下来。"},
        )
        schema["optional"]["llama参数"] = (
            "LLAMA_PARAMS",
            {"tooltip": "可选。连『ACE LLAMA参数』或『YuE2 LLAMA参数』节点设置上下文/线程/显存；不接则用全部默认值。"},
        )
        schema["optional"]["主题思想"] = (
            "STRING",
            {
                "default": "",
                "multiline": True,
                "tooltip": (
                    "【决定歌词写什么】用你自己的话写清楚这首歌要表达的主题思想、故事、情感与核心信息。"
                    "大模型会紧扣它创作每一句唱词，而不是自由发挥。结构（段落/句数/字数）由『参考歌词』决定。"
                    "留空则退回旧的自由创作行为。"
                ),
            },
        )
        schema["optional"]["参考歌词"] = (
            "STRING",
            {
                "default": "",
                "multiline": True,
                "tooltip": (
                    "可接『ACE翻唱：LRC转结构歌词』的『结构歌词』输出。"
                    "参考歌词是否带 ACE 可识别结构标签只由参考歌词本身决定，不受『严格约束原歌词』开关影响："
                    "歌曲创作：有可确认结构则按该结构的标签/顺序/句数/字数范围对齐写新词；无结构标签则把参考歌词仅作主题/情绪参考，并按 ACE 歌曲创作模板自拟标签化结构。"
                    "翻唱：有可确认结构则按该结构对齐写新词；无结构标签则不输出任何结构标签、只输出纯歌词正文（严格模式仍对齐句数/每句字数，宽松模式自由改写）。"
                    "纯音乐：忽略参考歌词，仅生成英文器乐 Caption。"
                ),
            },
        )
        schema["optional"]["严格约束原歌词"] = (
            "BOOLEAN",
            {
                "default": True,
                "tooltip": (
                    "不影响参考歌词结构是否确认：只要参考歌词含完整明确的 ACE 结构标签，三种模式都按该结构对齐（歌曲创作/翻唱）。"
                    "开启（默认）：严格二创——参考结构可确认时对齐标签/顺序/句数/每句字数；翻唱无结构时对齐原歌词句数与每句字数但不要结构标签；并检测是否照抄原词。"
                    "关闭：宽松模式——不强制句数/字数对齐，允许自由改写段落与句式，但仍禁止照抄原词；歌曲创作有参考结构时仍按参考结构对齐（参考歌词结构确认与严格开关无关）。"
                    "纯音乐不使用参考歌词。"
                    "可接『ACE翻唱：LRC转结构歌词』的『严格约束』输出。"
                ),
            },
        )
        schema["optional"].update(_strata_backend_inputs())
        return schema

    RETURN_TYPES = ("STRING", "STRING", "FLOAT")
    RETURN_NAMES = ("Caption", "Lyrics", "时长")
    FUNCTION = "compose"
    CATEGORY = "ace tools"
    DESCRIPTION = (
        "【Windows 专用】当前版本依赖 Windows 下的 llama-server.exe / PowerShell 与 Windows 路径配置，"
        "Ubuntu 直接同步会找不到引擎或模型。"
        "用本地 GGUF 大模型按 ACE Music V1 Flash 的格式生成 Caption（描述声音，非空）、"
        "Lyrics 与时长（秒, FLOAT）。三种制作类型的歌词规则与 Ubuntu 版一致："
        "歌曲创作始终输出带 ACE 结构标签的完整歌词（有参考结构按参考结构，否则按 ACE 模板自拟）；"
        "翻唱有确认的参考结构则按结构输出标签化歌词，否则只输出无标签纯歌词正文；"
        "纯音乐不生成歌词，只生成英文器乐 Caption，Lyrics 固定为空字符串。"
        "『总体思路』决定声音气质与 Caption；独立的『主题思想』决定每一句唱词写什么内容；"
        "『参考歌词』只决定结构（是否带 ACE 结构标签由参考歌词本身决定，不受严格开关影响）。"
        "前两路直接连 ACE 基础生成工作流的 Caption/Lyrics 输入，第三路连 Maximum duration。"
        "不输出 plan/abc：基础生成节点会自行生成曲谱；翻唱场景请用外部转谱节点。"
        "出完立刻卸载 LLM 释放显存。"
    )

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def compose(
        self,
        总体思路,
        制作类型,
        歌词语言,
        llm_model,
        vision_model,
        目标时长秒,
        seed,
        max_tokens,
        temperature,
        n_gpu_layers,
        重试次数,
        llama参数=None,
        参考图片=None,
        自定义LLM路径="",
        自定义视觉模型路径="",
        参考歌词="",
        严格约束原歌词=True,
        主题思想="",
        LLM后端=_default_llm_backend(),
        Strata工具包目录="",
        Strata模型=strata_runtime.default_model(),
        Strata启动档位=strata_runtime.DEFAULT_PROFILE,
        Strata自动启动=True,
        Strata用后卸载=True,
    ):
        started_at = time.time()
        ACE_LOGGER.info(
            "[ACE提示词] ===== 开始执行 ACE 提示词合成 =====\n"
            "  制作类型=%s | 歌词语言=%s | 目标时长=%ss | max_tokens=%s | temperature=%s | 重试次数=%s",
            制作类型,
            歌词语言,
            目标时长秒,
            max_tokens,
            temperature,
            重试次数,
        )
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")
        base_idea = idea  # original idea without the strict-lyrics appendix
        theme = str(主题思想 or "").strip()

        mode = str(制作类型 or "").strip()
        strict = 严格约束原歌词 is not False
        reference_lyrics = str(参考歌词 or "").strip()
        # 参考歌词是否带有 ACE 可识别的结构标签，只由参考歌词本身决定，
        # 不再受“严格约束原歌词”开关影响。三种制作类型的歌词规则：
        #   歌曲创作：始终生成标签化歌词；有参考结构则按参考结构，无结构则按 ACE 模板自拟结构。
        #   翻唱：有参考结构则按参考结构生成标签化歌词；无结构标签时生成无标签纯歌词。
        #   纯音乐：不生成歌词，只根据主题思想生成 ACE 标准 Caption，Lyrics 返回空字符串。
        reference_structure_confirmed = bool(
            reference_lyrics and composer.lyrics_has_confirmed_structure(reference_lyrics)
        )
        structure_confirmed = reference_structure_confirmed
        caption_only = mode == "纯音乐"
        plain_lyrics = bool(mode == "翻唱" and not reference_structure_confirmed)
        metric_hint = (
            composer.lyrics_metric_hint(reference_lyrics)
            if reference_lyrics
            and (structure_confirmed or (mode == "翻唱" and strict))
            else ""
        )
        content_source = "『歌词主题思想』" if theme else "『总体思路』"

        if not caption_only:
            if theme:
                idea = (
                    f"{idea}\n\n【歌词主题思想（决定每一句写什么内容）】\n{theme}\n"
                    "【主题思想要求】Lyrics 的每一句唱词都必须紧扣上面的主题思想来写——"
                    "围绕它表达指定的情感、故事与核心信息，不得写与主题无关的内容。"
                )
            if reference_lyrics:
                if structure_confirmed:
                    idea = (
                        f"{idea}\n\n【已确认的原曲歌词结构】\n"
                        f"{metric_hint}\n"
                        "【歌词结构要求（最高优先级）】\n"
                        "1. 写出与参考歌词结构对齐的全新歌词——段落标签、段落顺序、段落数、"
                        "每段句数、每句断行必须与上面的模板逐项一致；每句字数尽量落在模板"
                        "括号内给出的允许范围。\n"
                        f"2. 每一句歌词的具体内容都必须紧扣{content_source}来写，"
                        "不得写与主题无关的内容；禁止输出原曲的歌词或任何现成歌曲的歌词，"
                        "禁止照抄、改写或翻译参考原曲的字面用词。\n"
                        "3. 你没有被提供原曲歌词正文，因此不要去回忆或复述原曲歌词；"
                        "请完全按上面的结构模板原创新词。\n"
                        "4. 输出 Lyrics 时每句独占一行，不要把字数标注写进歌词。"
                    )
                elif mode == "翻唱":
                    if strict:
                        idea = (
                            f"{idea}\n\n【原曲歌词结构未确认】\n"
                            f"{metric_hint}\n"
                            "【翻唱要求（最高优先级）】\n"
                            "1. 参考歌词没有可确认的 [Verse]/[Chorus] 等 ACE 结构标签，"
                            "因此不要输出任何结构标签（如 [Verse]、[Chorus]、[Intro]、[Bridge]、[Outro]），"
                            "也不要自行分段；只输出纯歌词正文，每句独占一行。\n"
                            "2. 尽量保持与参考歌词相同的句数，并让每句字数落在上面逐句模板允许范围"
                            "（约 ±20%，至少 ±1 字）；可以按语义断句，但不得把多句拼成一行或把一句拆成多行。\n"
                            f"3. 每一句歌词的具体内容都必须紧扣{content_source}来写，"
                            "不得写与主题无关的内容；禁止输出原曲的歌词或任何现成歌曲的歌词，"
                            "禁止照抄、改写或翻译参考原曲的字面用词。\n"
                            "4. 输出 Lyrics 时每句独占一行，不要把字数标注写进歌词。"
                        )
                    else:
                        idea = (
                            f"{idea}\n\n【原曲歌词结构未确认】\n"
                            f"【参考原歌词（宽松模式：仅作主题/情绪参考）】\n{reference_lyrics}\n"
                            "【翻唱要求（最高优先级）】\n"
                            "1. 参考歌词没有 [Verse]/[Chorus]/[Intro] 等 ACE 结构标签，"
                            "因此 Lyrics 不要输出任何结构标签，也不要自行分段；只输出纯歌词正文，每句一行。\n"
                            f"2. 紧扣{content_source}创作全新歌词；宽松模式下允许自由改写段落、字数与句式，"
                            "但不得照抄、改写或翻译参考歌词字面。"
                        )
                else:  # 歌曲创作 + 参考歌词没有结构标签
                    idea = (
                        f"{idea}\n\n【参考歌词没有 ACE 识别的结构标签】\n"
                        f"参考歌词（仅作主题/情绪参考，禁止照抄其字句）：\n{reference_lyrics}\n"
                        "【歌曲创作要求（最高优先级）】\n"
                        "1. 参考歌词没有可确认的 [Verse]/[Chorus] 等段落结构，不要沿用它的无标签格式，"
                        "也不要输出无标签纯歌词。\n"
                        "2. 请按 ACE 歌曲创作模板，依据主题思想与目标时长自行设计适当的 ACE 结构标签"
                        "（如 [Intro]、[Verse]、[Pre-Chorus]、[Chorus]、[Bridge]、[Outro] 等，标签独占一行），"
                        "输出带结构标签的完整全新歌词。\n"
                        f"3. 每一句歌词的具体内容都必须紧扣{content_source}来写，"
                        "不得照抄、改写或翻译参考歌词字面；段落数、句数与每句字数可按歌曲创作需要自由设计。"
                    )
            elif mode == "翻唱":
                idea = (
                    f"{idea}\n\n【原曲歌词结构未确认】\n"
                    "没有可用的参考歌词结构标签。Lyrics 不要输出任何 [Verse]/[Chorus]/[Intro] 等结构标签，"
                    "也不要自行分段；只输出紧扣主题思想的纯歌词正文，每句一行。"
                )
            else:  # 歌曲创作 + 无参考歌词
                idea = (
                    f"{idea}\n\n【歌曲创作：无参考歌词结构】\n"
                    "没有可用的参考歌词结构。请按 ACE 歌曲创作模板，依据主题思想与目标时长自行设计"
                    "适当的 ACE 结构标签（如 [Verse]、[Chorus]、[Bridge]、[Outro] 等，标签独占一行），"
                    "输出带结构标签的完整全新歌词；不得输出无标签纯歌词。"
                )

        if caption_only:
            ACE_LOGGER.info(
                "[ACE提示词] 纯音乐模式：不生成歌词，仅根据主题思想生成 ACE Caption | "
                "忽略参考歌词 %d 字符 | 主题思想=%s",
                len(reference_lyrics),
                (theme[:80] + ("…" if len(theme) > 80 else "")) if theme else "<未填写>",
            )
        elif reference_lyrics:
            if structure_confirmed:
                mode_desc = "参考歌词结构已确认：输出标签化歌词并按参考结构对齐"
            elif mode == "翻唱":
                mode_desc = (
                    "参考歌词结构未确认：翻唱输出无标签纯歌词"
                    + ("（严格对齐原歌词句数/每句字数）" if strict else "（宽松参考）")
                )
            else:
                mode_desc = "参考歌词结构未确认：歌曲创作按 ACE 模板生成标签化歌词"
            ACE_LOGGER.info(
                "[ACE提示词] 参考歌词模式：%s | 参考歌词 %d 字符 | 结构确认=%s | 严格约束=%s | 主题思想=%s",
                mode_desc,
                len(reference_lyrics),
                "是" if structure_confirmed else "否",
                "是" if strict else "否",
                (theme[:80] + ("…" if len(theme) > 80 else "")) if theme else "<未填写>",
            )
        else:
            ACE_LOGGER.info(
                "[ACE提示词] 无参考歌词：%s | 主题思想=%s",
                "翻唱输出无标签纯歌词" if mode == "翻唱" else "歌曲创作按 ACE 模板生成标签化歌词",
                (theme[:80] + ("…" if len(theme) > 80 else "")) if theme else "<未填写>",
            )

        use_strata = strata_runtime.is_strata_backend(LLM后端)
        llama_backend_mode = strata_runtime.llama_backend_mode(LLM后端)
        has_image = 参考图片 is not None
        if use_strata:
            strata_root = strata_runtime.toolkit_dir(Strata工具包目录)
            model_path = None
            projector_path = None
            llama_params = None
        else:
            strata_root = None
            model_path = resolve_model(str(自定义LLM路径).strip() or llm_model)
            if vision_model == NO_VISION and not str(自定义视觉模型路径).strip():
                projector_path = None
            else:
                projector_path = resolve_model(str(自定义视觉模型路径).strip() or vision_model)
            if has_image and projector_path is None:
                raise ValueError("接了参考图片，但没有选择/填写视觉模型(mmproj)")

            llama_params = normalize_llama_params(llama参数)
        if caption_only:
            system_prompt = (
                "你是 ACE Music V1 Flash 的纯音乐 Caption 生成器。只输出一个 JSON 对象："
                "{\"Caption\": \"<非空英文器乐声音描述>\"}。"
                "不要输出 Lyrics、歌词、plan、abc、bpm、key 等其它字段，"
                "不要 Markdown、解释或思考过程。\n"
                "Caption 要求：英文、单行、必填非空；只描述器乐声音：体裁、编制乐器、情绪、混音、速度，"
                "可写 BPM/拍号/调性；允许出现 instrumental / no vocals / vocal-free，"
                "除此之外禁止出现任何人声、演唱、歌声或歌词描述。"
            )
            theme_block = theme if theme else "（未填写主题思想，按总体思路表达）"
            user_prompt = (
                f"歌曲总体思路：\n{base_idea}\n\n"
                f"【主题思想（Caption 必须体现其情绪、氛围与画面）】\n{theme_block}\n\n"
                f"制作类型：{mode}\n目标时长：约 {int(目标时长秒)} 秒（ACE 上限 600 秒）。\n"
                "只输出一个 Caption JSON；不生成任何歌词，Lyrics 输出为空字符串。"
            )
        else:
            system_prompt = composer.ace_build_system_prompt(mode, 歌词语言)
            user_prompt = composer.ace_build_user_prompt(idea, mode, int(目标时长秒))
            if mode == "翻唱" and not structure_confirmed:
                _tag_rule = (
                    "翻唱模式禁止输出空 Lyrics；必须输出带 [Verse]/[Chorus] 等结构标签的实际唱词，"
                    "按思路里的原曲结构填写，不允许输出空字符串或纯音乐。"
                )
                _plain_rule = (
                    "翻唱模式禁止输出空 Lyrics；原曲结构未确认时只输出纯歌词正文（每句一行），"
                    "不要输出任何 [Verse]/[Chorus] 等结构标签。"
                )
                if _tag_rule in system_prompt:
                    system_prompt = system_prompt.replace(_tag_rule, _plain_rule)
                else:
                    system_prompt += "\n" + _plain_rule
            elif mode == "歌曲创作":
                system_prompt += (
                    "\n歌曲创作必须输出带 ACE 结构标签（如 [Verse]、[Chorus] 等，标签独占一行）"
                    "的完整歌词，不得输出无标签纯歌词。"
                )

        model_desc = (
            f"Qwen4 Strata 便携版（目录 {strata_root}，模型 {Strata模型}，档位 {Strata启动档位}）"
            if use_strata
            else str(model_path)
        )
        ACE_LOGGER.info(
            "[ACE提示词] 提示词已构建：system %d 字符，user %d 字符 | 模型=%s",
            len(system_prompt),
            len(user_prompt),
            model_desc,
        )

        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        user_content = [{"type": "text", "text": user_prompt}]
        if has_image:
            user_content.append(
                {
                    "type": "text",
                    "text": "<Picture 1>：这张图的氛围/色彩/场景可作为 Caption 与歌词的创意参考。",
                }
            )
            user_content.append(
                {"type": "image_url", "image_url": {"url": _image_to_data_url(参考图片), "detail": "auto"}}
            )
        messages.append({"role": "user", "content": user_content})

        server = None
        last_error: Exception | None = None
        last_raw = ""

        def _ace_progress(message: str) -> None:
            ACE_LOGGER.info("[ACE提示词] %s", message)

        try:
            load_started = time.time()
            if use_strata:
                ACE_LOGGER.info(
                    "[ACE提示词] 正在连接 Qwen4 Strata 便携版（目录：%s，模型：%s，档位：%s；未运行时会自动启动并加载引擎）…",
                    strata_root,
                    Strata模型,
                    Strata启动档位,
                )
                server = _acquire_strata(
                    strata_root,
                    model=Strata模型,
                    profile=Strata启动档位,
                    alias=ACE_MODEL_ALIAS,
                    auto_start=bool(Strata自动启动),
                    unload_after=bool(Strata用后卸载),
                    progress=_ace_progress,
                )
            else:
                ACE_LOGGER.info(
                    "[ACE提示词] 正在等待本地大模型加载（模型：%s；首次加载可能需要 1~3 分钟，请耐心等待）…",
                    model_path,
                )
                server = YuE2PromptComposer._acquire(
                    model_path,
                    projector_path,
                    n_gpu_layers,
                    llama_params,
                    ACE_MODEL_ALIAS,
                    progress=_ace_progress,
                    backend_mode=llama_backend_mode,
                )
            ACE_LOGGER.info(
                "[ACE提示词] 模型已就绪（加载等待 %.1f 秒），开始生成 Caption/Lyrics",
                time.time() - load_started,
            )
            for attempt in range(int(重试次数) + 1):
                temp = temperature if attempt == 0 else min(1.0, temperature + 0.15)
                try:
                    ACE_LOGGER.info(
                        "[ACE提示词] 第 %d/%d 次生成中（temperature=%.2f，max_tokens=%d，seed=%d）…",
                        attempt + 1,
                        int(重试次数) + 1,
                        temp,
                        int(max_tokens),
                        int(seed) + attempt,
                    )
                    text, _usage = server.chat(
                        messages,
                        seed=int(seed) + attempt,
                        max_tokens=int(max_tokens),
                        temperature=temp,
                        grammar=JSON_GRAMMAR_ACE_CAPTION if caption_only else None,
                    )
                    last_raw = text
                    _debug_ace_output(f"[attempt {attempt + 1}]\n{text}")
                    ACE_LOGGER.info(
                        "[ACE提示词] 第 %d 次模型原始输出（%d 字符）：\n%s",
                        attempt + 1,
                        len(text),
                        text[:2000],
                    )
                    if caption_only:
                        caption = composer.ace_validate_caption(
                            composer.ace_extract_json(text).get("Caption", ""), mode
                        )
                        # 纯音乐：不生成歌词，也不沿用参考歌词；Lyrics 始终返回空字符串。
                        lyrics = ""
                        ACE_LOGGER.info(
                            "[ACE提示词] 纯音乐生成成功：仅 Caption（%d 字符，英文器乐描述），"
                            "Lyrics 按规则返回空字符串，总耗时 %.1f 秒",
                            len(caption),
                            time.time() - started_at,
                        )
                        return (caption, lyrics, float(目标时长秒))
                    caption, lyrics = composer.ace_parse_and_validate(
                        text, mode, require_structure=not plain_lyrics
                    )
                    if plain_lyrics:
                        lyrics = composer.lyrics_strip_structure(lyrics)
                    if mode == "歌曲创作" and not lyrics.strip():
                        raise ValueError(
                            "歌曲创作模式不允许空歌词：必须紧扣主题思想输出 ACE 结构标签歌词"
                            + (
                                "（按参考歌词结构对齐）"
                                if structure_confirmed
                                else "（按 ACE 歌曲创作模板自行设计结构标签）"
                            )
                        )
                    if mode == "翻唱" and not lyrics.strip():
                        if plain_lyrics:
                            raise ValueError(
                                "翻唱模式不允许空歌词：必须按主题思想输出纯歌词正文"
                                "（每句一行，不要任何结构标签）"
                            )
                        raise ValueError(
                            "翻唱模式不允许空歌词：必须按原曲结构输出带 [Verse]/[Chorus] 标签的实际唱词"
                        )
                    if reference_lyrics:
                        too_similar, copy_ratio, copy_run = composer.lyrics_looks_copied(
                            reference_lyrics, lyrics
                        )
                        ACE_LOGGER.info(
                            "[ACE提示词] 第 %d 次输出与原歌词查重：三字片段重合 %.1f%%，最长相同片段 %d 字（%s）",
                            attempt + 1,
                            copy_ratio * 100.0,
                            copy_run,
                            "疑似照抄" if too_similar else "通过",
                        )
                        if too_similar:
                            if strict:
                                raise ValueError(
                                    f"生成歌词与原歌词过于相似（三字片段重合 {copy_ratio:.0%}，"
                                    f"最长相同片段 {copy_run} 字），疑似照抄原歌词；"
                                    "必须紧扣主题思想原创全新的词"
                                )
                            ACE_LOGGER.warning(
                                "[ACE提示词] 宽松模式下输出与原歌词较相似（三字片段重合 %.0f%%），仅提醒不重试",
                                copy_ratio * 100.0,
                            )
                    # 新逻辑：
                    # - 参考歌词带有 ACE 结构标签时（歌曲创作 / 翻唱都一样），必须按参考结构对齐；
                    # - 参考歌词没有结构标签时：翻唱输出无标签纯歌词（严格模式下仍对齐原歌词句数/每句字数），
                    #   歌曲创作按 ACE 模板自行设计标签化结构（无结构模板可对齐，不做句数/字数对齐）。
                    check_structure = bool(reference_lyrics and structure_confirmed)
                    check_plain_metrics = bool(
                        strict
                        and reference_lyrics
                        and not structure_confirmed
                        and mode == "翻唱"
                    )
                    if check_structure or check_plain_metrics:
                        if check_structure:
                            mismatches = composer.lyrics_metric_mismatches(
                                reference_lyrics, lyrics
                            )
                            scope_desc = "段落标签/顺序/每段句数/每句字数"
                            retry_rule = (
                                "Lyrics 必须严格保留相同的段落标签与顺序，每段句数逐项一致，"
                                "每句字数必须落在模板允许范围，每句独占一行"
                            )
                        else:
                            mismatches = composer.lyrics_metric_mismatches(
                                reference_lyrics, lyrics, require_structure=False
                            )
                            scope_desc = "句数/每句字数"
                            retry_rule = (
                                "Lyrics 不要输出任何 [Verse]/[Chorus]/[Intro] 等结构标签，"
                                "必须保持与原歌词相同的句数，每句独占一行，"
                                "每句字数必须落在模板允许范围"
                            )
                        if mismatches:
                            detail = "；".join(mismatches[:4]) + (
                                "…" if len(mismatches) > 4 else ""
                            )
                            if attempt < int(重试次数):
                                theme_reminder = (
                                    "每一句内容都必须紧扣『主题思想』，不得写与主题无关的内容。"
                                    if theme else
                                    "但每一句都要用全新的词，禁止照抄参考歌词的字面。"
                                )
                                ACE_LOGGER.warning(
                                    "[ACE提示词] 第 %d 次输出未对齐原歌词的%s：%s，"
                                    "准备重试（第 %d/%d 次）…",
                                    attempt + 1,
                                    scope_desc,
                                    detail,
                                    attempt + 2,
                                    int(重试次数) + 1,
                                )
                                messages.append(
                                    {
                                        "role": "user",
                                        "content": (
                                            f"上一次输出的歌词未对齐参考原歌词模板（{detail}）。"
                                            f"请重新只输出一个 JSON 对象：{retry_rule}；"
                                            + theme_reminder
                                        ),
                                    }
                                )
                                last_error = ValueError(
                                    f"歌词未严格对齐原歌词的{scope_desc}：{detail}"
                                )
                                continue
                            if structure_confirmed:
                                ACE_LOGGER.warning(
                                    "[ACE提示词] 参考歌词结构对齐仍存在偏差（%s）；"
                                    "重试次数已用完，保留当前带 ACE 结构标签的歌词返回"
                                    "（不会退化为无标签或空歌词）；参考模板摘要：%s",
                                    detail,
                                    metric_hint[:600],
                                )
                            else:
                                ACE_LOGGER.warning(
                                    "[ACE提示词] 严格模式下纯歌词的%s仍未对齐（%s）；"
                                    "重试次数已用完，保留当前无结构纯歌词返回",
                                    scope_desc,
                                    detail,
                                )
                    word_lines = sum(
                        1
                        for line in lyrics.split("\n")
                        if line.strip() and not composer.ACE_LYRIC_TAG_RE.match(line.strip())
                    )
                    ACE_LOGGER.info(
                        "[ACE提示词] 生成成功：Caption %d 字符，Lyrics %d 字符 / %d 句，总耗时 %.1f 秒",
                        len(caption),
                        len(lyrics),
                        word_lines,
                        time.time() - started_at,
                    )
                    return (caption, lyrics, float(目标时长秒))
                except Exception as exc:  # noqa: BLE001 - retry on any parse/validate error
                    last_error = exc
                    ACE_LOGGER.warning(
                        "[ACE提示词] 第 %d/%d 次生成失败或需重试：%s",
                        attempt + 1,
                        int(重试次数) + 1,
                        exc,
                    )
                    if caption_only:
                        correction = (
                            f"上一次输出无效：{exc}。请只输出一个 JSON 对象："
                            "{\"Caption\": \"<非空英文器乐声音描述>\"}，"
                            "不要 Lyrics/歌词字段、占位符或解释；Caption 只描述器乐声音，"
                            "不得出现人声/演唱/歌声/歌词描述。"
                        )
                    elif "过于相似" in str(exc) or "照抄" in str(exc):
                        if structure_confirmed:
                            lyrics_rule = (
                                "段落标签/顺序/每段句数对齐已确认的参考结构模板，每句字数落在模板允许范围，每句独占一行，"
                            )
                        elif mode == "歌曲创作":
                            lyrics_rule = (
                                "按 ACE 歌曲创作模板输出带 [Verse]/[Chorus] 等结构标签（标签独占一行）的"
                                "全新歌词，不得输出无标签纯歌词，每句一行，"
                            )
                        elif strict:
                            lyrics_rule = (
                                "不要输出任何结构标签，保持与原歌词相同的句数，每句字数落在模板允许范围，"
                                "只输出纯歌词正文，每句一行，"
                            )
                        else:
                            lyrics_rule = "不要输出任何结构标签，只输出纯歌词正文，每句一行，"
                        correction = (
                            "上一次输出把原曲歌词的句子照搬了进来，违反二创规则。"
                            "请重新只输出一个 JSON 对象：Lyrics 必须紧扣『主题思想』或『总体思路』写全新的词，"
                            + lyrics_rule
                            + "但不得复用原曲歌词或任何现成歌曲的字句。"
                        )
                    elif mode == "歌曲创作" and "空歌词" in str(exc):
                        structure_rule = (
                            "Lyrics 必须按参考歌词结构对齐：段落标签、段落顺序、每段句数、每句字数都要符合参考模板，每句独占一行。"
                            if structure_confirmed
                            else "Lyrics 必须按 ACE 歌曲创作模板自行设计结构：输出带 [Verse]/[Chorus] 等 ACE 可识别结构标签（标签独占一行）的完整歌词，不得输出无标签纯歌词或空歌词。"
                        )
                        correction = (
                            "上一次输出违反了歌曲创作规则：Lyrics 不能为空，也不能只有结构标签。"
                            "请重新只输出一个 JSON 对象，" + structure_rule
                        )
                    elif mode == "翻唱" and "空歌词" in str(exc):
                        if plain_lyrics:
                            correction = (
                                "上一次输出违反了翻唱规则：Lyrics 不能为空，也不能只有结构标签。"
                                "请重新只输出一个 JSON 对象，Lyrics 必须是紧扣主题思想的纯歌词正文，"
                                "每句独占一行，不要输出任何 [Verse]/[Chorus] 等结构标签。"
                            )
                        else:
                            correction = (
                                "上一次输出违反了翻唱规则：Lyrics 不能为空。"
                                "请重新只输出一个 JSON 对象，Lyrics 必须是带 [Verse]/[Chorus] "
                                "等结构标签的中文唱词，段落数、每段行数与思路里的原曲结构一致。"
                            )
                    else:
                        if structure_confirmed:
                            lyrics_rule = (
                                "Lyrics 必须保留与参考结构一致的段落标签与每段句数，每句字数落在模板允许范围；"
                            )
                        elif mode == "歌曲创作":
                            lyrics_rule = (
                                "Lyrics 必须按 ACE 歌曲创作模板输出带 [Verse]/[Chorus] 等 ACE 结构标签"
                                "（标签独占一行）的完整歌词，不得输出无标签纯歌词，每句一行；"
                            )
                        elif strict and reference_lyrics:
                            lyrics_rule = (
                                "Lyrics 只输出纯歌词正文，每句一行，不要任何结构标签；"
                                "必须保持与原歌词相同的句数，每句字数落在模板允许范围；"
                            )
                        else:
                            lyrics_rule = "Lyrics 只输出纯歌词正文，每句一行，不要任何结构标签；"
                        correction = (
                            f"上一次输出无效：{exc}。请重新只输出一个 JSON 对象："
                            "Caption 必须是非空英文声音描述，Lyrics 必须是实际唱词；"
                            + lyrics_rule
                            + "禁止用 ... 等省略号或占位符代替内容。"
                        )
                    messages.append({"role": "user", "content": correction})
            snippet = last_raw[:500].replace("\n", "\\n") if last_raw else "<空>"
            ACE_LOGGER.error(
                "[ACE提示词] 生成失败（重试 %d 次后仍未通过）：%s",
                重试次数,
                last_error,
            )
            raise RuntimeError(
                f"生成 Caption/Lyrics 失败（重试 {重试次数} 次后）：{last_error}。"
                f"模型原始输出片段：{snippet}"
            )
        finally:
            ACE_LOGGER.info(
                "[ACE提示词] 执行结束，卸载本地大模型并释放显存（总耗时 %.1f 秒）",
                time.time() - started_at,
            )
            if use_strata and server is not None:
                server.release()
            else:
                release_resources()


class YuE2LlamaParams:
    """Common llama launch parameters with defaults, plus a text box for extras."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "上下文长度": (
                    "INT",
                    {
                        "default": 8192, "min": 512, "max": 131072, "step": 512,
                        "tooltip": "llama 的 --ctx-size。越大越吃显存，歌词一般 8192 够用。",
                    },
                ),
                "CPU线程数": (
                    "INT",
                    {"default": 0, "min": 0, "max": 128, "step": 1,
                     "tooltip": "server 的 --threads / python 的 n_threads。0=自动。"},
                ),
                "flash_attn": (
                    ["auto", "on", "off"],
                    {"default": "auto", "tooltip": "--flash-attn，Flash Attention 加速（需模型/后端支持）。"},
                ),
                "KV缓存量化": (
                    ["q8_0", "f16", "bf16", "q4_0", "q8_1"],
                    {"default": "q8_0", "tooltip": "--cache-type-k / --cache-type-v。q8_0 省显存，f16 质量略好。"},
                ),
                "并行槽位": (
                    "INT",
                    {"default": 1, "min": 1, "max": 8, "step": 1,
                     "tooltip": "--parallel。本节点单路生成，保持 1 即可。"},
                ),
                "fit显存限制MiB": (
                    "INT",
                    {"default": 1536, "min": 0, "max": 16384, "step": 256,
                     "tooltip": "--fit-target。llama-server 自动适配显存的目标占用(MiB)；0=关闭 fit。"},
                ),
                "图片最小token": (
                    "INT",
                    {"default": 1024, "min": 64, "max": 8192, "step": 64,
                     "tooltip": "--image-min-tokens（接参考图时用）。"},
                ),
                "图片最大token": (
                    "INT",
                    {"default": 1024, "min": 64, "max": 8192, "step": 64,
                     "tooltip": "--image-max-tokens（接参考图时用）。"},
                ),
                "额外参数": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "tooltip": (
                            "每行一个参数，原样追加到 llama-server 命令行（可覆盖上面的选项），"
                            "例如：--rope-scaling linear\\n--rope-scale 2。"
                            "python 模式下如需覆盖 Llama 构造参数，填 JSON：{\"llama_kwargs\": {\"flash_attn\": true}}。"
                        ),
                    },
                ),
            },
        }

    RETURN_TYPES = ("LLAMA_PARAMS",)
    RETURN_NAMES = ("llama参数",)
    FUNCTION = "build"
    CATEGORY = "yue2 tools"
    DESCRIPTION = (
        "YuE2 提示词合成器的 llama 启动参数：常用项有默认值，额外参数在文本框里输入。"
        "输出连到 YuE2 提示词合成器的『llama参数』输入；不接该节点则合成器用全部默认值。"
    )

    def build(self, 上下文长度, CPU线程数, flash_attn, KV缓存量化, 并行槽位,
              fit显存限制MiB, 图片最小token, 图片最大token, 额外参数=""):
        extra_args: list[str] = []
        llama_kwargs: dict = {}
        text = str(额外参数 or "").strip()
        if text:
            stripped = text.lstrip()
            if stripped.startswith("{"):
                # JSON form: allows llama_kwargs / extra_args override.
                try:
                    obj = json.loads(stripped)
                    if isinstance(obj, dict):
                        llama_kwargs = dict(obj.get("llama_kwargs") or {})
                        extra_args = [str(a) for a in (obj.get("extra_args") or [])]
                    else:
                        raise ValueError("JSON 顶层必须是对象")
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"额外参数不是合法 JSON 对象：{exc}") from exc
            else:
                # One argument per line (shell-like split on whitespace).
                extra_args = shlex.split(text)
        params = {
            "ctx_size": int(上下文长度),
            "n_threads": int(CPU线程数),
            "flash_attn": str(flash_attn),
            "cache_type": str(KV缓存量化),
            "parallel": int(并行槽位),
            "fit_target_mib": int(fit显存限制MiB),
            "image_min_tokens": int(图片最小token),
            "image_max_tokens": int(图片最大token),
            "extra_args": extra_args,
            "llama_kwargs": llama_kwargs,
        }
        return (params,)


class AceLlamaParams(YuE2LlamaParams):
    """ACE 提示词合成器使用的 llama 启动参数（字段与 YuE2 版完全一致）。"""

    CATEGORY = "ace tools"
    DESCRIPTION = (
        "ACE 提示词合成器的 llama 启动参数：常用项有默认值，额外参数在文本框里输入。"
        "输出连到 ACE 提示词合成器的『llama参数』输入；不接该节点则合成器用全部默认值。"
    )


class TextJoinWithSource:
    """按『拼接数量』把前 N 段文本拼成带来源标注的文档文本。

    典型用法：ACE 工作流里把 Caption（歌曲风格）接『文本1』、Lyrics 接『文本2』，
    拼接数量=2，来源标注=「歌曲风格|歌词」，输出再连内置 Save Text 节点存成 .txt/.md。
    来源标注用 | 或换行分隔多个来源名，依次对应文本1、文本2……
    """

    MAX_SEGMENTS = 16

    @classmethod
    def INPUT_TYPES(cls):
        required = {
            "拼接数量": (
                "INT",
                {
                    "default": 2,
                    "min": 1,
                    "max": cls.MAX_SEGMENTS,
                    "step": 1,
                    "tooltip": "实际参与拼接的段落数；只取前 N 个『文本』输入，后面的忽略。",
                },
            ),
            "来源标注": (
                "STRING",
                {
                    "multiline": False,
                    "default": "歌曲风格|歌词",
                    "tooltip": (
                        "用 | 或换行分隔来源名，依次对应文本1、文本2……（旧工作流里的换行仍兼容）；"
                        "某项为空或数量不足时自动用『来源 N』。单行输入，不占大文本框。"
                    ),
                },
            ),
        }
        for i in range(1, cls.MAX_SEGMENTS + 1):
            required[f"文本{i}"] = (
                "STRING",
                {
                    "multiline": True,
                    "default": "",
                    "tooltip": f"第 {i} 段文本；只有拼接数量 >= {i} 时才生效。",
                },
            )
        return {
            "required": required,
            "optional": {
                "段落间空行": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "tooltip": "开启时段落之间空一行（\\n\\n），关闭时只换一行（\\n）。",
                    },
                ),
                "包含序号": (
                    "BOOLEAN",
                    {"default": False, "tooltip": "在来源标注前加『1. 』这样的序号。"},
                ),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("拼接文本",)
    FUNCTION = "join"
    CATEGORY = "text"
    DESCRIPTION = (
        "通用字符串拼接：用『拼接数量』控制前 N 段文本参与拼接，每段单独一行来源标注+换行正文，"
        "段间默认空行。把输出连到 ComfyUI 内置 Save Text 即可存成文档。"
    )

    def join(self, 拼接数量, 来源标注, 段落间空行=True, 包含序号=False, **文本段):
        n = max(1, min(self.MAX_SEGMENTS, int(拼接数量)))
        label_text = (
            str(来源标注 or "")
            .replace("|", "\n")
            .replace("；", "\n")
            .replace(";", "\n")
            .replace("、", "\n")
        )
        labels = [line.strip() for line in label_text.splitlines()]
        parts = []
        for idx in range(n):
            raw = 文本段.get(f"文本{idx + 1}", "")
            text = str(raw or "").rstrip()
            label = labels[idx] if idx < len(labels) and labels[idx] else f"来源 {idx + 1}"
            head = f"{idx + 1}. " if 包含序号 else ""
            parts.append(f"【{head}{label}】\n{text}")
        separator = "\n\n" if 段落间空行 else "\n"
        return (separator.join(parts),)


class AceCoverAudioToScorePlan:
    """Transcribe a referenced song (MP3/WAV) into ACE Music Flash's abc + plan inputs."""

    NO_ENCODER = "(未安装 SheetSage2 音频编码器，见 README)"

    @classmethod
    def INPUT_TYPES(cls):
        try:
            import folder_paths

            encoders = folder_paths.get_filename_list("audio_encoders")
        except Exception:
            encoders = []
        if not encoders:
            encoders = [cls.NO_ENCODER]
        return {
            "required": {
                "audio": ("AUDIO", {"tooltip": "LoadAudio 节点输出的 AUDIO；MP3/WAV 都可以。"}),
                "audio_encoder_name": (
                    encoders,
                    {
                        "default": encoders[0],
                        "tooltip": "必须是 SheetSage2 音频编码器（sheetsage2_bf16.safetensors），放到 ComfyUI/models/audio_encoders/。",
                    },
                ),
            },
            "optional": {
                "caption": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                        "tooltip": "新翻唱的风格描述。留空时根据转录出的调性/速度/拍号自动生成。",
                    },
                ),
                "mode": (
                    ["full", "melody"],
                    {
                        "default": "full",
                        "tooltip": "full=旋律+和弦（更贴近原曲）；melody=仅旋律（伴奏自由度更高）。",
                    },
                ),
                "language": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "原歌词语言代码（官方如 zh / yue / en / ja / ko），写入 plan 的 language 字段；非英文歌词建议填写并在 Caption 中写明语言。留空则 plan 不写 language（ACE 对有歌词时会默认 en）。",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "FLOAT", "INT", "STRING", "INT", "STRING", "STRING")
    RETURN_NAMES = ("abc", "plan", "duration", "bpm", "keyscale", "timesignature", "caption", "structure_hint")
    FUNCTION = "convert"
    CATEGORY = "audio/ace"
    DESCRIPTION = (
        "用 SheetSage2 把参考歌曲转成 ABC 乐谱，并从乐谱头生成 ACE Music Flash 需要的 YAML plan。"
        "abc 和 plan 可直接接到『ACE Music Flash Generate Music』的 abc / plan 输入。"
        "caption 是可直接给 ACE 的纯风格描述；structure_hint 是给 LLM 提示词合成器的原曲结构提示。"
    )

    @staticmethod
    def _load_encoder(name):
        if name == AceCoverAudioToScorePlan.NO_ENCODER:
            raise RuntimeError(
                "未找到 SheetSage2 音频编码器。请下载 "
                "https://huggingface.co/Comfy-Org/YuE2/resolve/main/audio_encoders/sheetsage2_bf16.safetensors "
                "放到 ComfyUI/models/audio_encoders/ 后重启 ComfyUI。"
            )
        import folder_paths
        import comfy.utils
        from comfy.audio_encoders import audio_encoders as audio_encoder_module

        path = folder_paths.get_full_path_or_raise("audio_encoders", name)
        sd = comfy.utils.load_torch_file(path, safe_load=True)
        try:
            encoder = audio_encoder_module.load_audio_encoder_from_sd(sd)
        finally:
            del sd
        if encoder is None or not hasattr(encoder, "generate_abc"):
            raise RuntimeError(
                f"音频编码器 {name!r} 不是 SheetSage2 转录模型，无法生成 ABC。"
            )
        return encoder

    def convert(self, audio, audio_encoder_name, caption="", mode="full", language=""):
        if not isinstance(audio, dict) or "waveform" not in audio or "sample_rate" not in audio:
            raise RuntimeError("audio 输入无效：请从 LoadAudio 节点连接 AUDIO。")
        sample_rate = int(audio["sample_rate"])
        if sample_rate <= 0:
            raise RuntimeError("音频采样率无效。")
        waveform = audio["waveform"]
        duration = float(waveform.shape[-1]) / float(sample_rate)
        if duration <= 0:
            raise RuntimeError("音频长度为 0，无法转录。")

        encoder = None
        try:
            encoder = self._load_encoder(audio_encoder_name)
            scores = encoder.generate_abc(
                waveform, sample_rate, melody_only=(mode == "melody")
            )
        finally:
            if encoder is not None:
                del encoder
            gc.collect()
            try:
                import comfy.model_management

                comfy.model_management.soft_empty_cache(force=True)
            except Exception:
                pass

        if not scores or not str(scores[0]).strip():
            raise RuntimeError("SheetSage2 没有从这段音频中读出乐谱，请试试更干净的音频或更短的片段。")
        abc = str(scores[0]).strip() + "\n"
        meta = parse_abc_header(abc)
        # Always keep the SheetSage2 elements (key/BPM/meter/mode/language/
        # duration) in the caption; a user-supplied style caption is prefixed,
        # never replaced by the transcription-derived metadata.
        base_caption = compose_caption(caption, meta, duration, mode, language)
        hint = structure_hint(abc)
        # Keep ACE inputs clean: caption must be a pure style description (the
        # official template asks for the sound, not LLM instructions); the Chinese
        # structure hint is exposed separately for the LLM composer / LRC node.
        # plan.caption is likewise kept free of hints, and language is written to
        # the plan so non-English lyrics are not silently encoded as English.
        plan = build_plan(base_caption, meta, duration, language)
        return (
            abc,
            plan,
            duration,
            int(meta["bpm"]),
            str(meta["keyscale"]),
            int(meta["timesignature"]),
            base_caption,
            hint,
        )


class AceCoverLoadLyricsTxt:
    """Load a reference-lyrics txt/lrc from ComfyUI/input for ACE cover mode."""

    @staticmethod
    def _list_lyric_files() -> list[str]:
        import os

        import folder_paths

        base = folder_paths.get_input_directory()
        files: list[str] = []
        for root, _dirs, names in os.walk(base):
            for name in names:
                if name.lower().endswith((".txt", ".lrc")):
                    rel = os.path.relpath(os.path.join(root, name), base)
                    files.append(rel.replace("\\", "/"))
        return sorted(files)

    @classmethod
    def INPUT_TYPES(cls):
        try:
            files = cls._list_lyric_files()
        except Exception:
            files = []
        if not files:
            files = ["<把歌词txt或lrc放进ComfyUI/input目录>"]
        return {
            "required": {
                "歌词文件": (
                    files,
                    {"tooltip": "从 ComfyUI/input 目录选择 .txt 或 .lrc；也可点下面的『上传歌词文件』按钮直接上传（存到 input/ace_lyrics）。放在子目录里也会列出。"},
                ),
            },
            "optional": {
                "保留时间戳": (
                    "BOOLEAN",
                    {
                        "default": False,
                        "tooltip": "默认关=去掉LRC时间戳，直接给提示词合成器当字数模板；开=保留时间轴，接到『ACE翻唱：LRC转结构歌词』做段落对齐。",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("参考歌词",)
    FUNCTION = "load"
    CATEGORY = "ace tools"
    DESCRIPTION = "读取 ComfyUI/input 下的原歌词 txt/lrc（可点『上传歌词文件』按钮上传），输出给『ACE 提示词合成器』的『参考歌词』输入，用于约束字数和断句。"

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def load(self, 歌词文件, 保留时间戳=False):
        import os

        import folder_paths

        base = os.path.abspath(folder_paths.get_input_directory())
        path = os.path.abspath(os.path.join(base, 歌词文件))
        try:
            inside = os.path.commonpath([base, path]) == base
        except ValueError:
            inside = False
        if not inside:
            raise RuntimeError(f"歌词路径 {歌词文件!r} 不在 ComfyUI/input 目录内。")
        if not os.path.isfile(path):
            raise RuntimeError(f"找不到歌词文件：{歌词文件!r}（请放在 ComfyUI/input 目录）")
        raw = Path(path).read_bytes()
        text = None
        for encoding in ("utf-8-sig", "utf-8", "gbk"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise RuntimeError(f"歌词文件 {歌词文件!r} 不是 UTF-8 或 GBK 编码，无法读取。")
        if 保留时间戳:
            cleaned = text.strip()
        else:
            cleaned = "\n".join(content for _stamp, content in ace_lrc.parse_lrc(text))
        return (cleaned.strip(),)


class AceCoverLoadCaptionLyricsTxt:
    """读取『风格 + 歌词』txt，拆成 caption / lyrics 两个字符串输出。

    支持『带来源拼接文本』+ Save Text 存出的格式：
        【1. 歌曲风格】
        <caption>

        【2. 歌词】
        <lyrics>
    也兼容无序号的【歌曲风格】/【歌词】，以及英文 Caption/Lyrics 标注。

    既可以选文件/上传，也可以从『文本』输入口连一个 STRING：
    连进来的内容若是文件路径就读取文件，否则直接当作文本解析。
    """

    _SECTION_RE = re.compile(r"^\s*【\s*(?:\d+\s*[.．、]\s*)?(.+?)\s*】\s*$")
    _CAPTION_LABELS = {"歌曲风格", "风格", "曲风", "caption", "style", "歌曲风格描述"}
    _LYRICS_LABELS = {"歌词", "参考歌词", "结构歌词", "lyrics", "lyric"}
    _NO_FILE = "<不读取文件（走提示词优化器重新生成）>"

    @staticmethod
    def _list_caption_files() -> list[str]:
        import os

        import folder_paths

        files: list[str] = []
        for prefix, getter in (
            ("output/", folder_paths.get_output_directory),
            ("input/", folder_paths.get_input_directory),
        ):
            try:
                base = getter()
            except Exception:
                continue
            for root, _dirs, names in os.walk(base):
                for name in names:
                    if name.lower().endswith((".txt", ".md")):
                        rel = os.path.relpath(os.path.join(root, name), base)
                        files.append(prefix + rel.replace("\\", "/"))
        return sorted(files)

    @classmethod
    def INPUT_TYPES(cls):
        try:
            files = cls._list_caption_files()
        except Exception:
            files = []
        files = [cls._NO_FILE] + files
        return {
            "required": {
                "文件": (
                    files,
                    {
                        "tooltip": (
                            "默认为『不读取文件』：已有文件=False，工作流会走『提示词优化器』重新生成。"
                            "要复用已生成的风格与歌词时，再从 ComfyUI/output（也包含 input）选择"
                            "含【1. 歌曲风格】/【2. 歌词】的 txt/md，或点『上传风格歌词文件』按钮上传。"
                            "若『文本』输入口有连线，则以连线内容为准，本项被忽略。"
                        )
                    },
                ),
            },
            "optional": {
                "文本": (
                    "STRING",
                    {
                        "forceInput": True,
                        "tooltip": (
                            "可接任意 STRING 输出：接文件路径则读取该 txt，接文本则直接按"
                            "【歌曲风格】/【歌词】拆分；纯歌词文本会被当作 lyrics、caption 留空。"
                        ),
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "BOOLEAN", "STRING")
    RETURN_NAMES = ("caption", "lyrics", "已有文件", "文本")
    FUNCTION = "load"
    CATEGORY = "ace tools"
    DESCRIPTION = (
        "加载一个『风格 + 歌词』txt 文件（如 output/ACE-cover-lrc-_00002.txt），"
        "按【1. 歌曲风格】/【2. 歌词】拆成 caption 与 lyrics；"
        "『已有文件』输出可用于 easy ifElse 路由：为真时跳过 LLM 生成组，"
        "直接复用已生成的风格与歌词。默认选『不读取文件』（已有文件=False），"
        "工作流会走『提示词优化器』重新生成；也可从『文本』输入口连入文件路径或文本内容。"
    )

    @classmethod
    def parse(cls, text: str, allow_plain: bool = False) -> tuple[str, str]:
        caption: list[str] = []
        lyrics: list[str] = []
        current: list[str] | None = None
        for line in text.splitlines():
            match = cls._SECTION_RE.match(line)
            if match:
                label = match.group(1).strip().lower()
                if label in cls._CAPTION_LABELS:
                    current = caption
                elif label in cls._LYRICS_LABELS:
                    current = lyrics
                else:
                    current = None
                continue
            if current is not None:
                current.append(line)
        cap = "\n".join(caption).strip()
        lyr = "\n".join(lyrics).strip()
        if not cap and not lyr:
            if allow_plain and text.strip():
                return "", text.strip()
            raise RuntimeError(
                "没有读到【歌曲风格】/【歌词】段落；请确认文件形如：\n"
                "【1. 歌曲风格】\n<风格描述>\n\n【2. 歌词】\n<歌词>"
            )
        return cap, lyr

    @staticmethod
    def read_text_file(name: str) -> str:
        import folder_paths

        name = str(name or "").strip()
        if not name:
            raise RuntimeError("请先选择一个『风格+歌词』txt 文件。")
        if name.startswith("output/"):
            base = Path(folder_paths.get_output_directory())
            rel = name[len("output/") :]
        elif name.startswith("input/"):
            base = Path(folder_paths.get_input_directory())
            rel = name[len("input/") :]
        else:
            base = Path(folder_paths.get_output_directory())
            rel = name
        path = (base / rel).resolve()
        try:
            path.relative_to(base.resolve())
        except ValueError:
            raise RuntimeError(f"文件路径不合法：{name!r}")
        if not path.is_file():
            raise RuntimeError(f"找不到文件：{path}（请重新选择或上传）")
        for encoding in ("utf-8-sig", "utf-8", "gbk"):
            try:
                return path.read_text(encoding=encoding)
            except UnicodeDecodeError:
                continue
        raise RuntimeError(f"文件 {name!r} 不是 UTF-8 或 GBK 编码，无法读取。")

    def load(self, 文件, 文本=None):
        selected = str(文件 or "").strip()
        if selected == self._NO_FILE or selected.startswith("<把『风格+歌词』"):
            # Explicit "no file" (also the old empty-list placeholder): route to
            # the prompt optimizer instead of a stale saved file.
            return "", "", False, ""
        if 文本 is not None and str(文本).strip():
            value = str(文本).strip()
            looks_like_path = (
                "/" in value
                or "\\" in value
                or value.lower().endswith((".txt", ".md", ".lrc"))
                or Path(value).is_file()
            )
            if looks_like_path:
                try:
                    text = self.read_text_file(value)
                    cap, lyr = self.parse(text)
                    return cap, lyr, True, text
                except RuntimeError:
                    # It looked like a path but isn't readable; treat it as text.
                    pass
            cap, lyr = self.parse(value, allow_plain=True)
            return cap, lyr, True, value
        try:
            text = self.read_text_file(文件)
            cap, lyr = self.parse(text)
        except RuntimeError:
            # No usable saved file: let the workflow fall back to generating one.
            return "", "", False, ""
        return cap, lyr, True, text


class AceCoverLrcToStructuredLyrics:
    """Add [Verse]/[Chorus] tags to a timestamp-only LRC using the ABC structure."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "lrc歌词": (
                    "STRING",
                    {
                        "multiline": True,
                        "tooltip": "原始LRC文本（含 [mm:ss.xx] 时间轴）。可接『ACE翻唱：读取歌词TXT』并打开『保留时间戳』。",
                    },
                ),
            },
            "optional": {
                "原曲结构": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "接『ACE翻唱：MP3转ABC与plan』的『原曲结构』（结构提示）输出即可：里面含『原曲结构（由ABC提取）：intro 2小节 / verse 4小节 ...』。留空或解析不到结构时视为未确认：只输出纯歌词，不添加结构标签。",
                    },
                ),
                "bpm": ("INT", {"default": 0, "min": 0, "max": 300, "step": 1,
                                "advanced": True, "tooltip": "从ABC解析出的速度；>0时按小节时长精确切分。可接转谱节点的 bpm 输出（INT）。"}),
                "拍号": ("INT", {"default": 4, "min": 1, "max": 16, "step": 1,
                               "advanced": True, "tooltip": "每小节拍数，一般用4；可接转谱节点的 timesignature 输出。"}),
                "音频时长秒": ("FLOAT", {"default": 0.0, "min": 0.0, "max": 600.0, "step": 1.0,
                                   "advanced": True, "tooltip": "bpm=0时按比例分配段落时长；可接转谱节点的 duration 输出。"}),
                "严格约束原歌词": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "tooltip": (
                            "开启（默认）：结构已确认时，把结构歌词当已确认结构模板（段落标签、顺序、每段句数对齐），"
                            "并按『主题思想』二创新歌词；结构未确认时不添加任何结构标签，只输出纯歌词正文；"
                            "两种模式都不允许照抄原词。"
                            "关闭：只把原歌词当主题/情绪参考，可自由改写段落、字数与句式。"
                            "把本节点的『严格约束』输出接到提示词合成器的同名输入即可生效。"
                        ),
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "BOOLEAN")
    RETURN_NAMES = ("结构歌词", "分段明细", "严格约束")
    FUNCTION = "convert"
    CATEGORY = "ace tools"
    DESCRIPTION = (
        "下载来的LRC通常只有时间轴没有段落标签。本节点利用ABC转谱得到的段落/小节数与BPM，"
        "按时间戳把每句歌词归到对应段落，输出带 [Verse]/[Chorus] 标签、可直接喂给 ACE 提示词合成器的 txt。"
        "若没有可解析的 ABC 段落结构（无法确认原曲结构），则不猜测标签，只输出纯歌词正文。"
        "『严格约束』输出随开关切换，接到提示词合成器的同名输入即可控制是否按结构二创新歌词（而非照抄原词）。"
    )

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def convert(self, lrc歌词, 原曲结构="", bpm=0, 拍号=4, 音频时长秒=0.0, 严格约束原歌词=True):
        tagged = ace_lrc.lrc_to_structured_lyrics(
            lrc歌词,
            structure=原曲结构,
            bpm=float(bpm or 0),
            meter=int(拍号 or 4),
            duration=float(音频时长秒 or 0),
        )
        if not tagged:
            raise RuntimeError("没有从LRC中读到带时间戳的歌词，请检查输入是否形如 [00:12.34]歌词。")
        debug = ace_lrc.structure_debug(
            lrc歌词,
            原曲结构,
            bpm=float(bpm or 0),
            meter=int(拍号 or 4),
            duration=float(音频时长秒 or 0),
        )
        return (tagged, debug, 严格约束原歌词 is not False)


NODE_CLASS_MAPPINGS = {
    "YuE2PromptComposer": YuE2PromptComposer,
    "AceCoverAudioToScorePlan": AceCoverAudioToScorePlan,
    "AceCoverLoadLyricsTxt": AceCoverLoadLyricsTxt,
    "AceCoverLoadCaptionLyricsTxt": AceCoverLoadCaptionLyricsTxt,
    "AceCoverLrcToStructuredLyrics": AceCoverLrcToStructuredLyrics,
    "YuE2LlamaParams": YuE2LlamaParams,
    "AceMusicPromptComposer": AceMusicPromptComposer,
    "AceLlamaParams": AceLlamaParams,
    "TextJoinWithSource": TextJoinWithSource,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "YuE2PromptComposer": "YuE2 提示词合成器",
    "YuE2LlamaParams": "YuE2 LLAMA参数",
    "AceMusicPromptComposer": "ACE 提示词合成器（Windows）",
    "AceLlamaParams": "ACE LLAMA参数",
    "TextJoinWithSource": "带来源拼接文本",
    "AceCoverAudioToScorePlan": "ACE翻唱：MP3转ABC与plan",
    "AceCoverLoadLyricsTxt": "ACE翻唱：读取歌词TXT",
    "AceCoverLoadCaptionLyricsTxt": "ACE翻唱：读取风格与歌词TXT",
    "AceCoverLrcToStructuredLyrics": "ACE翻唱：LRC转结构歌词",
}
