"""ComfyUI node: turn a song idea into YuE2 style + lyrics via a local GGUF LLM."""
from __future__ import annotations

import base64
import copy
import io
import json
import logging
import shlex

import numpy as np
from PIL import Image

from . import composer
from .llama_runtime import (
    ACE_MODEL_ALIAS,
    DEFAULT_LLM,
    DEFAULT_MMPROJ,
    NO_VISION,
    model_options,
    normalize_llama_params,
    release_resources,
    resolve_model,
)

LOGGER = logging.getLogger("ComfyUI.YuE2PromptComposer")
ACE_LOGGER = logging.getLogger("ComfyUI.AceMusicPromptComposer")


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
    ):
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")

        # Custom absolute paths take priority over the dropdown selection.
        model_path = resolve_model(str(自定义LLM路径).strip() or llm_model)
        if vision_model == NO_VISION and not str(自定义视觉模型路径).strip():
            projector_path = None
        else:
            projector_path = resolve_model(str(自定义视觉模型路径).strip() or vision_model)
        has_image = 参考图片 is not None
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
            server = self._acquire(model_path, projector_path, n_gpu_layers, llama_params)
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
            release_resources()

    @staticmethod
    def _acquire(model_path, projector_path, n_gpu_layers, llama_params, alias=None):
        from .llama_runtime import MANAGER

        kwargs = {
            "model": model_path,
            "mmproj": projector_path,
            "n_gpu_layers": int(n_gpu_layers),
            "params": llama_params,
        }
        if alias is not None:
            kwargs["alias"] = alias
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
                "tooltip": "用一两句话描述歌曲：主题、情绪、风格、场景、演唱语言等。",
            },
        )
        required["制作类型"] = (
            composer.ACE_VALID_TYPES,
            {
                "default": "歌曲创作",
                "tooltip": "ACE 基础生成支持的类型：歌曲创作/纯音乐/翻唱。翻唱只生成风格与对齐歌词，abc/plan 由外部转谱节点提供。",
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
        return schema

    RETURN_TYPES = ("STRING", "STRING", "FLOAT")
    RETURN_NAMES = ("Caption", "Lyrics", "时长")
    FUNCTION = "compose"
    CATEGORY = "ace tools"
    DESCRIPTION = (
        "输入歌曲总体思路，用本地 GGUF 大模型按 ACE Music V1 Flash 的格式生成 "
        "Caption（描述声音，非空）、Lyrics（结构标签独占行）与时长（秒, FLOAT）。"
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
    ):
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")

        model_path = resolve_model(str(自定义LLM路径).strip() or llm_model)
        if vision_model == NO_VISION and not str(自定义视觉模型路径).strip():
            projector_path = None
        else:
            projector_path = resolve_model(str(自定义视觉模型路径).strip() or vision_model)
        has_image = 参考图片 is not None
        if has_image and projector_path is None:
            raise ValueError("接了参考图片，但没有选择/填写视觉模型(mmproj)")

        llama_params = normalize_llama_params(llama参数)
        system_prompt = composer.ace_build_system_prompt(制作类型, 歌词语言)
        user_prompt = composer.ace_build_user_prompt(idea, 制作类型, int(目标时长秒))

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
        try:
            server = YuE2PromptComposer._acquire(
                model_path, projector_path, n_gpu_layers, llama_params, ACE_MODEL_ALIAS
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
                    ACE_LOGGER.info("[ACE提示词] 模型原始输出(第%d次):\n%s", attempt + 1, text[:2000])
                    caption, lyrics = composer.ace_parse_and_validate(text, 制作类型)
                    return (caption, lyrics, float(目标时长秒))
                except Exception as exc:  # noqa: BLE001 - retry on any parse/validate error
                    last_error = exc
            snippet = last_raw[:500].replace("\n", "\\n") if last_raw else "<空>"
            raise RuntimeError(
                f"生成 Caption/Lyrics 失败（重试 {重试次数} 次后）：{last_error}。"
                f"模型原始输出片段：{snippet}"
            )
        finally:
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
    拼接数量=2，来源标注=「歌曲风格\\n歌词」，输出再连内置 Save Text 节点存成 .txt/.md。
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
                    "multiline": True,
                    "default": "歌曲风格\n歌词",
                    "tooltip": (
                        "每行一个来源名，依次对应文本1、文本2……；"
                        "某行为空或行数不足时自动用『来源 N』。"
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
        labels = [line.strip() for line in str(来源标注 or "").splitlines()]
        parts = []
        for idx in range(n):
            raw = 文本段.get(f"文本{idx + 1}", "")
            text = str(raw or "").rstrip()
            label = labels[idx] if idx < len(labels) and labels[idx] else f"来源 {idx + 1}"
            head = f"{idx + 1}. " if 包含序号 else ""
            parts.append(f"【{head}{label}】\n{text}")
        separator = "\n\n" if 段落间空行 else "\n"
        return (separator.join(parts),)


NODE_CLASS_MAPPINGS = {
    "YuE2PromptComposer": YuE2PromptComposer,
    "YuE2LlamaParams": YuE2LlamaParams,
    "AceMusicPromptComposer": AceMusicPromptComposer,
    "AceLlamaParams": AceLlamaParams,
    "TextJoinWithSource": TextJoinWithSource,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "YuE2PromptComposer": "YuE2 提示词合成器",
    "YuE2LlamaParams": "YuE2 LLAMA参数",
    "AceMusicPromptComposer": "ACE 提示词合成器",
    "AceLlamaParams": "ACE LLAMA参数",
    "TextJoinWithSource": "带来源拼接文本",
}
