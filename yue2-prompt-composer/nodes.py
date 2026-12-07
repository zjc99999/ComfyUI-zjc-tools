"""ComfyUI node: turn a song idea into YuE2 style + lyrics via a local GGUF LLM."""
from __future__ import annotations

import base64
import io
import logging

import numpy as np
from PIL import Image

from . import composer
from .llama_runtime import (
    DEFAULT_LLM,
    DEFAULT_MMPROJ,
    NO_VISION,
    model_options,
    release_resources,
    resolve_model,
)

LOGGER = logging.getLogger("ComfyUI.YuE2PromptComposer")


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
                    {"default": 2048, "min": 256, "max": 8192, "step": 128, "advanced": True},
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
                "上下文长度": (
                    "INT",
                    {
                        "default": 8192, "min": 512, "max": 131072, "step": 512,
                        "advanced": True, "tooltip": "llama 的 --ctx-size。越大越吃显存，歌词一般 8192 够用。",
                    },
                ),
                "CPU线程数": (
                    "INT",
                    {
                        "default": 0, "min": 0, "max": 128, "step": 1,
                        "advanced": True, "tooltip": "server 的 --threads / python 的 n_threads。0=自动。",
                    },
                ),
                "flash_attn": (
                    ["auto", "on", "off"],
                    {"default": "auto", "advanced": True, "tooltip": "--flash-attn，Flash Attention 加速（需模型/后端支持）。"},
                ),
                "KV缓存量化": (
                    ["q8_0", "f16", "bf16", "q4_0", "q8_1"],
                    {"default": "q8_0", "advanced": True, "tooltip": "--cache-type-k / --cache-type-v。q8_0 省显存，f16 质量略好。"},
                ),
                "并行槽位": (
                    "INT",
                    {
                        "default": 1, "min": 1, "max": 8, "step": 1,
                        "advanced": True, "tooltip": "--parallel。本节点单路生成，保持 1 即可。",
                    },
                ),
                "fit显存限制MiB": (
                    "INT",
                    {
                        "default": 1536, "min": 0, "max": 16384, "step": 256,
                        "advanced": True, "tooltip": "--fit-target。llama-server 自动适配显存的目标占用(MiB)；0=关闭 fit。",
                    },
                ),
                "重试次数": (
                    "INT",
                    {"default": 1, "min": 0, "max": 3, "step": 1, "advanced": True},
                ),
            },
            "optional": {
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
    CATEGORY = "feimao tools"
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
        上下文长度,
        CPU线程数,
        flash_attn,
        KV缓存量化,
        并行槽位,
        fit显存限制MiB,
        重试次数,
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
            server = self._acquire(
                model_path, projector_path, n_gpu_layers, 上下文长度, CPU线程数,
                flash_attn, KV缓存量化, 并行槽位, fit显存限制MiB,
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
            release_resources()

    @staticmethod
    def _acquire(model_path, projector_path, n_gpu_layers, ctx_size, n_threads,
                 flash_attn, cache_type, parallel, fit_target_mib):
        from .llama_runtime import MANAGER

        return MANAGER.acquire(
            model=model_path,
            mmproj=projector_path,
            ctx_size=int(ctx_size),
            n_gpu_layers=int(n_gpu_layers),
            fit=int(fit_target_mib) > 0,
            fit_target_mib=int(fit_target_mib),
            n_threads=int(n_threads),
            flash_attn=str(flash_attn),
            cache_type_k=str(cache_type),
            cache_type_v=str(cache_type),
            parallel=int(parallel),
        )


NODE_CLASS_MAPPINGS = {"YuE2PromptComposer": YuE2PromptComposer}
NODE_DISPLAY_NAME_MAPPINGS = {"YuE2PromptComposer": "YuE2 提示词合成器"}
