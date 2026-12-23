"""YuE2 提示词合成器的平台变体节点。

由现有『YuE2 提示词合成器』(YuE2PromptComposer) 拷贝出两份：
- 『YuE2 提示词合成器（Ubuntu）』：业务提示词、输出键（音乐描述/歌词/时长）与校验规则不变；
  LLM 引擎及模型选择与『ACE 提示词合成器（Ubuntu）』一致（LMR 三后端）。
- 『YuE2 提示词合成器（Windows）』：业务提示词、输出键（音乐描述/歌词/时长）与校验规则不变；
  LLM 引擎及模型选择与『ACE 提示词合成器（Windows）』一致（内嵌 / 外部 llama.cpp / Qwen4 便携版 Strata）。
"""

import copy
import logging

from . import composer, strata_runtime
from .ace_ubuntu_nodes import (
    BACKEND_EMBEDDED,
    AceMusicPromptComposerUbuntu,
    _LmrLlamaSession,
    _LmrStrataSession,
    _backend_kind,
    _lmr_dir,
)
from .llama_runtime import NO_VISION, normalize_llama_params, release_resources, resolve_model
from .nodes import YuE2PromptComposer, _image_to_data_url

LOGGER = logging.getLogger("ComfyUI.YuE2PromptComposer")

# ACE Ubuntu 节点中「LLM 引擎及模型选择」部分的输入项（严格复用，避免与 ACE Ubuntu 漂移）
_UBUNTU_BACKEND_KEYS = (
    "LLM后端",
    "LMR项目目录",
    "LMR外部模型",
    "LMR_Strata路由",
    "LMR自动启动",
    "LMR用后释放",
    "自定义LMR外部模型ID",
    "自定义LMR_Strata路由ID",
)

# ACE Windows 节点中「LLM 引擎及模型选择」部分的输入项（来自 nodes._strata_backend_inputs()）
_WINDOWS_BACKEND_KEYS = (
    "LLM后端",
    "Strata工具包目录",
    "Strata模型",
    "Strata启动档位",
    "Strata自动启动",
    "Strata用后卸载",
)


class YuE2PromptComposerWindows(YuE2PromptComposer):
    """拷贝自 YuE2PromptComposer，LLM 引擎及模型选择对齐 ACE 提示词合成器（Windows）。"""

    DESCRIPTION = (
        "拷贝自『YuE2 提示词合成器』（Windows 版）：业务提示词、输出键（音乐描述/歌词/时长）与校验规则不变；"
        "LLM 引擎及模型选择与『ACE 提示词合成器（Windows）』一致（内嵌 / 外部 llama.cpp / Qwen4 便携版 Strata）。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        schema = copy.deepcopy(YuE2PromptComposer.INPUT_TYPES())
        schema["optional"]["LLM后端"] = copy.deepcopy(
            _windows_ace_schema()["optional"]["LLM后端"]
        )
        return schema


class YuE2PromptComposerUbuntu:
    """拷贝自 YuE2PromptComposer，LLM 引擎及模型选择对齐 ACE 提示词合成器（Ubuntu）。"""

    DESCRIPTION = (
        "拷贝自『YuE2 提示词合成器』（Ubuntu 版）：业务提示词、输出键（音乐描述/歌词/时长）与校验规则不变；"
        "LLM 引擎及模型选择与『ACE 提示词合成器（Ubuntu）』一致（内嵌 / 外部 llama.cpp（LMR 启动） / "
        "Qwen4 Strata（LMR 启动））。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        # 从 YuE2 的基础输入项出发，移除 Windows 的后端项，替换为 ACE Ubuntu 的 LMR 后端项。
        schema = copy.deepcopy(YuE2PromptComposer.INPUT_TYPES())
        optional = schema["optional"]
        for key in _WINDOWS_BACKEND_KEYS:
            optional.pop(key, None)
        ace_ubuntu_optional = AceMusicPromptComposerUbuntu.INPUT_TYPES()["optional"]
        for key in _UBUNTU_BACKEND_KEYS:
            optional[key] = copy.deepcopy(ace_ubuntu_optional[key])
        backend_item = optional["LLM后端"]
        backend_tooltip = backend_item[1].get("tooltip", "")
        backend_item[1]["tooltip"] = (
            "与『ACE 提示词合成器（Ubuntu）』相同的三后端选择（YuE2 提示词业务与输出键不变）：" + backend_tooltip
        )
        return schema

    RETURN_TYPES = ("STRING", "STRING", "FLOAT")
    RETURN_NAMES = ("音乐描述", "歌词", "时长")
    FUNCTION = "compose"
    CATEGORY = "yue2 tools"
    DESCRIPTION = DESCRIPTION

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
        LLM后端=BACKEND_EMBEDDED,
        LMR项目目录="",
        LMR外部模型="",
        LMR_Strata路由="",
        LMR自动启动=True,
        LMR用后释放=True,
        自定义LMR外部模型ID="",
        自定义LMR_Strata路由ID="",
    ):
        # ---- 以下业务提示词、参考图片处理、重试与校验逻辑与 YuE2PromptComposer.compose 完全一致 ----
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")

        # ---- LLM 引擎及模型选择：与 AceMusicPromptComposerUbuntu.compose 一致 ----
        backend_kind = _backend_kind(LLM后端)
        has_image = 参考图片 is not None
        model_path = None
        projector_path = None
        llama_params = None
        model_desc = ""
        if backend_kind == "embedded":
            model_path = resolve_model(str(自定义LLM路径).strip() or llm_model)
            if vision_model == NO_VISION and not str(自定义视觉模型路径).strip():
                projector_path = None
            else:
                projector_path = resolve_model(str(自定义视觉模型路径).strip() or vision_model)
            if has_image and projector_path is None:
                raise ValueError("接了参考图片，但没有选择/填写视觉模型(mmproj)")
            llama_params = normalize_llama_params(llama参数)
            model_desc = str(model_path)
        elif backend_kind == "external":
            model_id = str(自定义LMR外部模型ID or "").strip() or str(LMR外部模型 or "").strip()
            if not model_id or model_id.startswith("<"):
                raise RuntimeError(
                    "没有可用的 LMR 外部模型：请检查『LMR项目目录』与『LMR外部模型』"
                    "（组合框未刷新时可通过『自定义LMR外部模型ID』手填 LMR 模型 ID）。"
                )
            model_desc = f"LMR llama.cpp 路由模型 {model_id}（LMR 目录 {_lmr_dir(LMR项目目录)}）"
        else:
            route_id = (
                str(自定义LMR_Strata路由ID or "").strip()
                or str(LMR_Strata路由 or "").strip()
            )
            if not route_id or route_id.startswith("<"):
                raise RuntimeError(
                    "没有可用的 LMR Strata 路由：请检查『LMR项目目录』与『LMR_Strata路由』"
                    "（组合框未刷新时可通过『自定义LMR_Strata路由ID』手填路由 id）。"
                )
            model_desc = f"LMR Strata 路由 {route_id}（LMR 目录 {_lmr_dir(LMR项目目录)}）"

        system_prompt = composer.build_system_prompt(制作类型, 歌词语言)
        user_prompt = composer.build_user_prompt(idea, 制作类型, int(目标时长秒))
        LOGGER.info(
            "[YuE2提示词-Ubuntu] 提示词已构建：system %d 字符，user %d 字符 | 模型=%s",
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
        external_backend = backend_kind != "embedded"

        def _yue2_progress(message: str) -> None:
            LOGGER.info("[YuE2提示词-Ubuntu] %s", message)

        try:
            if backend_kind == "embedded":
                LOGGER.info(
                    "[YuE2提示词-Ubuntu] 正在使用 ComfyUI 内嵌 llama-cpp-python 加载模型（模型：%s；首次加载可能需要 1~3 分钟，请耐心等待）…",
                    model_path,
                )
                # 不传 ACE_MODEL_ALIAS：继续沿用 YuE2 的 JSON grammar（style/lyrics）。
                server = YuE2PromptComposer._acquire(
                    model_path,
                    projector_path,
                    n_gpu_layers,
                    llama_params,
                    progress=_yue2_progress,
                    backend_mode="python",
                )
            elif backend_kind == "external":
                LOGGER.info(
                    "[YuE2提示词-Ubuntu] 正在通过 LMR 启动/加载外部 llama.cpp 模型（模型：%s；项目目录：%s）…",
                    model_id,
                    _lmr_dir(LMR项目目录),
                )
                server = _LmrLlamaSession(
                    LMR项目目录,
                    model_id,
                    auto_start=bool(LMR自动启动),
                    release_after=bool(LMR用后释放),
                    progress=_yue2_progress,
                )
                server.start()
            else:
                LOGGER.info(
                    "[YuE2提示词-Ubuntu] 正在通过 LMR 启动 Qwen4 Strata 路由（路由：%s；项目目录：%s）…",
                    route_id,
                    _lmr_dir(LMR项目目录),
                )
                server = _LmrStrataSession(
                    LMR项目目录,
                    route_id,
                    auto_start=bool(LMR自动启动),
                    release_after=bool(LMR用后释放),
                    progress=_yue2_progress,
                )
                server.start()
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
                    LOGGER.info("[YuE2提示词-Ubuntu] 模型原始输出(第%d次):\n%s", attempt + 1, text[:2000])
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
            if external_backend and server is not None:
                server.release()
            else:
                release_resources()


def _windows_ace_schema():
    """返回 ACE Windows 合成器的 INPUT_TYPES，用于校验/对齐 Windows 后端输入项。"""
    from .nodes import AceMusicPromptComposer

    return AceMusicPromptComposer.INPUT_TYPES()


YUE2_PLATFORM_NODE_CLASS_MAPPINGS = {
    "YuE2PromptComposerUbuntu": YuE2PromptComposerUbuntu,
    "YuE2PromptComposerWindows": YuE2PromptComposerWindows,
}
YUE2_PLATFORM_NODE_DISPLAY_NAME_MAPPINGS = {
    "YuE2PromptComposerUbuntu": "YuE2 提示词合成器（Ubuntu）",
    "YuE2PromptComposerWindows": "YuE2 提示词合成器（Windows）",
}

__all__ = [
    "YuE2PromptComposerUbuntu",
    "YuE2PromptComposerWindows",
    "YUE2_PLATFORM_NODE_CLASS_MAPPINGS",
    "YUE2_PLATFORM_NODE_DISPLAY_NAME_MAPPINGS",
]
