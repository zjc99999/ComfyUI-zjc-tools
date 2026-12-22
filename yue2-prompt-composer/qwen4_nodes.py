"""Qwen4 Strata（本机便携版）通用提示词优化节点。

与 YuE2/ACE 的 composer 不同，这个节点面向任意目标（图像 / 视频 / 音乐 / 自定义 JSON 结构），
把用户输入的提示词优化后，以两类输出返回：
- 优化提示词：主提示词字符串（方便直接连下游节点）；
- 结构化结果JSON：包含所有字段的完整 JSON（方便再加工）。

底层复用 `strata_runtime.StrataServer`（按需启动便携版、用前清显存/内存、用后卸载）。
"""
from __future__ import annotations

import json

from . import strata_runtime
from .nodes import _image_to_data_url

LOGGER = strata_runtime.LOGGER

TARGET_TYPES = ("通用图像", "通用视频", "通用音乐", "自定义")

SCHEMA_GENERIC_IMAGE = {
    "type": "object",
    "properties": {
        "优化提示词": {"type": "string"},
        "负面提示词": {"type": "string"},
        "要点": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["优化提示词", "负面提示词", "要点"],
    "additionalProperties": False,
}
SCHEMA_GENERIC_VIDEO = {
    "type": "object",
    "properties": {
        "优化提示词": {"type": "string"},
        "镜头与运动": {"type": "string"},
        "时长建议": {"type": "string"},
        "要点": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["优化提示词", "镜头与运动", "时长建议", "要点"],
    "additionalProperties": False,
}
SCHEMA_GENERIC_MUSIC = {
    "type": "object",
    "properties": {
        "优化提示词": {"type": "string"},
        "风格描述": {"type": "string"},
        "歌词": {"type": "string"},
        "要点": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["优化提示词", "风格描述", "要点"],
    "additionalProperties": False,
}
SCHEMA_CUSTOM_DEFAULT = {
    "type": "object",
    "properties": {"优化提示词": {"type": "string"}},
    "required": ["优化提示词"],
    "additionalProperties": False,
}

SYSTEM_IMAGE = (
    "你是图像生成提示词优化专家。把用户输入改写为可直接用于文生图/图生图模型的完整提示词：\n"
    "- 保留用户原意与主体；补充主体细节、场景环境、构图与镜头、光线、色彩、材质、风格与画质词；\n"
    "- 不要堆砌无关内容，不要添加图中不存在的角色；若用户未指定风格，给出一个稳妥合适的风格；\n"
    "- 用连贯、清晰的自然语言写出优化提示词，语言与用户输入一致（默认中文）；\n"
    "- 『负面提示词』给出通用排除项（低质量、模糊、畸形、文字水印等），可为空字符串；\n"
    "- 『要点』列出 2~6 条你采用的优化策略；\n"
    "- 只输出一个符合给定 JSON 结构的对象，不要 Markdown 代码块、解释或思考过程。"
)
SYSTEM_VIDEO = (
    "你是视频生成提示词优化专家。把用户输入改写为可直接用于视频生成模型的完整提示词：\n"
    "- 保留用户原意与主体动作；写清主体、场景、光线、风格与画质；\n"
    "- 『镜头与运动』说明景别、机位、运镜（推拉摇移跟、固定等）、焦段与运动节奏；\n"
    "- 『时长建议』给出合适的秒数（如 5 秒、10 秒）或镜头节奏说明；\n"
    "- 『优化提示词』写成连贯的一段式视频提示词，语言与用户输入一致（默认中文）；\n"
    "- 『要点』列出 2~6 条你采用的优化策略；\n"
    "- 只输出一个符合给定 JSON 结构的对象，不要 Markdown 代码块、解释或思考过程。"
)
SYSTEM_MUSIC = (
    "你是音乐生成提示词优化专家。把用户输入改写为可直接用于音乐/歌曲生成模型的完整提示词：\n"
    "- 保留用户原意；『风格描述』写清曲风、情绪、节奏/BPM、配器、人声类型与混音质感；\n"
    "- 『歌词』只写用户明确要求或输入中给出的歌词内容（没有就留空字符串），不要凭空编造完整歌曲；\n"
    "- 『优化提示词』写成一段可直接喂给音乐模型的综合描述，语言与用户输入一致（默认中文）；\n"
    "- 『要点』列出 2~6 条你采用的优化策略；\n"
    "- 只输出一个符合给定 JSON 结构的对象，不要 Markdown 代码块、解释或思考过程。"
)
SYSTEM_CUSTOM = (
    "你是严格按用户给定 JSON 结构输出结果的提示词优化/结构化助手。\n"
    "- 根据用户填写的『提示词』与『总体思路』（如有），产出符合给定 JSON 结构的对象；\n"
    "- 如果结构里包含『优化提示词』或 prompt 之类的字段，把优化后的完整提示词写进该字段；\n"
    "- 不要输出 JSON 结构之外的字段；不要 Markdown 代码块、解释或思考过程。"
)


def _default_fields_schema() -> dict:
    return json.loads(json.dumps(SCHEMA_CUSTOM_DEFAULT))


def _build_contract(target_type: str, custom_schema_text: str = "") -> tuple[dict, str, str]:
    """返回 (json_schema, schema_name, system_prompt)。"""
    target = str(target_type or TARGET_TYPES[0]).strip()
    if target == "通用图像":
        return SCHEMA_GENERIC_IMAGE, "qwen4_generic_image", SYSTEM_IMAGE
    if target == "通用视频":
        return SCHEMA_GENERIC_VIDEO, "qwen4_generic_video", SYSTEM_VIDEO
    if target == "通用音乐":
        return SCHEMA_GENERIC_MUSIC, "qwen4_generic_music", SYSTEM_MUSIC
    if target == "自定义":
        text = str(custom_schema_text or "").strip()
        if not text:
            return _default_fields_schema(), "qwen4_custom_default", SYSTEM_CUSTOM
        try:
            schema = json.loads(text)
        except ValueError as error:
            raise ValueError(f"自定义JSON结构不是合法的 JSON：{error}") from error
        if not isinstance(schema, dict):
            raise ValueError("自定义JSON结构的根必须是 JSON Schema 对象（{...}）")
        root_type = schema.get("type", "object")
        if root_type != "object":
            raise ValueError(f"自定义JSON结构的根 type 必须是 \"object\"，当前是 {root_type!r}")
        props = schema.get("properties")
        if not isinstance(props, dict) or not props:
            raise ValueError("自定义JSON结构缺少 properties 对象（至少定义一个字段）")
        return schema, "qwen4_custom", SYSTEM_CUSTOM
    raise ValueError(f"未知的目标类型：{target}。可选：{', '.join(TARGET_TYPES)}")


def _extract_json_object(text: str):
    """从模型输出里提取 JSON 对象（容忍代码块围栏/前后说明文字）。"""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("模型输出为空")
    candidates = [raw]
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        candidates.append("\n".join(lines).strip())
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start:end + 1])
    last_error: Exception | None = None
    for candidate in candidates:
        if not candidate.strip():
            continue
        try:
            data = json.loads(candidate)
        except ValueError as error:
            last_error = error
            continue
        if isinstance(data, dict):
            return data
        last_error = ValueError("JSON 根不是对象")
    raise ValueError(f"模型输出不是有效的 JSON 对象：{last_error}")


def _json_type_ok(value, expected) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "null":
        return value is None
    return True


def _validate_schema(value, schema, path: str = "") -> list[str]:
    """轻量 JSON Schema 校验（type/required/properties/items/enum），只用于本地兜底。"""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors
    expected = schema.get("type")
    if isinstance(expected, str):
        if not _json_type_ok(value, expected):
            errors.append(f"{path or '/'} 应为 {expected}，实际为 {type(value).__name__}")
            return errors
    elif isinstance(expected, list) and expected:
        if not any(_json_type_ok(value, item) for item in expected):
            errors.append(f"{path or '/'} 类型不在允许范围内 {expected}")
            return errors
    enum = schema.get("enum")
    if isinstance(enum, list) and enum and value not in enum:
        errors.append(f"{path or '/'} 取值不在枚举范围内")
    if isinstance(value, dict):
        required = schema.get("required") or []
        for key in required:
            if key not in value:
                errors.append(f"{path}/{key} 缺失")
        properties = schema.get("properties") or {}
        if isinstance(properties, dict):
            for key, sub_schema in properties.items():
                if key in value:
                    errors.extend(_validate_schema(value[key], sub_schema, f"{path}/{key}"))
        additional = schema.get("additionalProperties")
        if additional is False and isinstance(properties, dict):
            for key in value:
                if key not in properties:
                    errors.append(f"{path}/{key} 是未定义的字段")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(_validate_schema(item, schema["items"], f"{path}/{index}"))
    return errors


def _primary_prompt(obj: dict, schema: dict) -> str:
    preferred = ("优化提示词", "优化后的提示词", "prompt", "optimized_prompt", "text", "content", "提示词")
    for key in preferred:
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # 其次取 schema 中第一个 string 字段
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if isinstance(properties, dict):
        for key, sub in properties.items():
            value = obj.get(key)
            if isinstance(sub, dict) and sub.get("type") == "string" and isinstance(value, str) and value.strip():
                return value.strip()
    # 再退回到任意顶层非空字符串
    for value in obj.values():
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise ValueError("JSON 结果中没有可用的优化提示词字符串字段")


class Qwen4StrataPromptOptimizer:
    """用 Qwen4 Strata 便携版优化任意提示词，并返回结构化结果。"""

    @classmethod
    def INPUT_TYPES(cls):
        toolkit = strata_runtime.DEFAULT_TOOLKIT
        return {
            "required": {
                "提示词": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "tooltip": "要优化的原始提示词/需求描述。",
                    },
                ),
                "目标类型": (
                    list(TARGET_TYPES),
                    {
                        "default": TARGET_TYPES[0],
                        "tooltip": "通用图像/通用视频/通用音乐会使用内置的结构化输出模板；自定义则由你提供 JSON 结构。",
                    },
                ),
                "seed": (
                    "INT",
                    {"default": 0, "min": 0, "max": 0xFFFFFFFFFFFFFFFF, "control_after_generate": True},
                ),
                "max_tokens": (
                    "INT",
                    {"default": 2048, "min": 128, "max": 8192, "step": 128, "advanced": True},
                ),
                "temperature": (
                    "FLOAT",
                    {"default": 0.6, "min": 0.0, "max": 2.0, "step": 0.05, "advanced": True},
                ),
                "重试次数": (
                    "INT",
                    {"default": 1, "min": 0, "max": 3, "step": 1, "advanced": True},
                ),
                "工具包目录": (
                    "STRING",
                    {
                        "default": toolkit,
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
                "启动档位": (
                    strata_runtime.tier_options(),
                    {
                        "default": strata_runtime.default_tier(),
                        "tooltip": "默认 64k-df2（64K · DFlash2）；可选『跟随便携版默认』。",
                    },
                ),
                "自动启动": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "服务未运行时自动调用便携版启动器。"},
                ),
                "用后卸载": (
                    "BOOLEAN",
                    {"default": True, "tooltip": "请求结束后 /unload 卸载引擎释放显存/内存；下次请求自动重载。"},
                ),
            },
            "optional": {
                "总体思路": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "tooltip": "可选。补充目标、受众、用途等总体约束。",
                    },
                ),
                "自定义系统提示词": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "advanced": True,
                        "tooltip": "可选。覆盖默认的系统提示词（JSON 结构约束仍由服务端自动追加）。",
                    },
                ),
                "自定义JSON结构": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "advanced": True,
                        "tooltip": "仅目标类型=自定义时生效：JSON Schema 对象文本（根 type=object）。留空则用单字段 {\"优化提示词\": string}。",
                    },
                ),
                "参考图片": (
                    "IMAGE",
                    {"tooltip": "可选。作为优化参考图；需要底层 Strata 服务支持图片输入。"},
                ),
            },
        }

    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("优化提示词", "结构化结果JSON")
    FUNCTION = "optimize"
    CATEGORY = "qwen4 tools"
    DESCRIPTION = (
        "使用 Qwen4 Strata 本机便携版（默认档位 64k-df2）优化任意提示词。"
        "输出『优化提示词』与完整的『结构化结果JSON』；"
        "支持通用图像/通用视频/通用音乐与自定义 JSON Schema。"
        "用前清理 ComfyUI 显存/内存，按需自动启动便携版，用后卸载引擎。"
    )

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def optimize(
        self,
        提示词,
        目标类型,
        seed,
        max_tokens,
        temperature,
        重试次数,
        工具包目录,
        Strata模型,
        启动档位,
        自动启动,
        用后卸载,
        总体思路="",
        自定义系统提示词="",
        自定义JSON结构="",
        参考图片=None,
    ):
        prompt = str(提示词 or "").strip()
        if not prompt:
            raise ValueError("请先填写提示词")
        schema, schema_name, system_prompt = _build_contract(目标类型, 自定义JSON结构)
        custom_system = str(自定义系统提示词 or "").strip()
        if custom_system:
            system_prompt = custom_system
        idea = str(总体思路 or "").strip()

        user_text_parts = []
        if idea:
            user_text_parts.append(f"【总体思路/用途】\n{idea}")
        user_text_parts.append(f"【提示词】\n{prompt}")
        if 参考图片 is not None:
            user_text_parts.append("【参考图片】上面的图片可作为风格/内容参考。")
        user_text_parts.append("请严格按系统要求的 JSON 结构输出一个 JSON 对象。")
        user_text = "\n\n".join(user_text_parts)

        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        if 参考图片 is not None:
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": _image_to_data_url(参考图片), "detail": "auto"}},
                    ],
                }
            )
        else:
            messages.append({"role": "user", "content": user_text})

        server = None
        last_error: Exception | None = None
        last_raw = ""
        try:
            server = strata_runtime.StrataServer(
                工具包目录,
                model=Strata模型,
                profile=启动档位,
                alias="qwen4-prompt-optimizer",
                auto_start=bool(自动启动),
                unload_after=bool(用后卸载),
                schema=schema,
                schema_name=schema_name,
            )
            try:
                server.start()
            except Exception:
                try:
                    server.release()
                except Exception:  # noqa: BLE001
                    pass
                raise
            for attempt in range(int(重试次数) + 1):
                temp = temperature if attempt == 0 else min(1.0, float(temperature) + 0.15)
                try:
                    text, _usage = server.chat(
                        messages,
                        seed=int(seed) + attempt,
                        max_tokens=int(max_tokens),
                        temperature=temp,
                        schema=schema,
                        schema_name=schema_name,
                    )
                    last_raw = text
                    LOGGER.info("[Qwen4 Strata] 模型原始输出(第%d次):\n%s", attempt + 1, text[:2000])
                    obj = _extract_json_object(text)
                    errors = _validate_schema(obj, schema)
                    if errors:
                        raise ValueError("输出不符合 JSON 结构：" + "；".join(errors[:5]))
                    primary = _primary_prompt(obj, schema)
                    structured = json.dumps(obj, ensure_ascii=False, indent=2)
                    return primary, structured
                except Exception as exc:  # noqa: BLE001 - retry on any parse/validate error
                    last_error = exc
                    if attempt < int(重试次数):
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"上一次输出无效：{exc}。请重新只输出一个符合系统要求的 JSON 对象，"
                                    "不要 Markdown 代码块、解释或思考过程。"
                                ),
                            }
                        )
            snippet = last_raw[:500].replace("\n", "\\n") if last_raw else "<空>"
            raise RuntimeError(
                f"优化提示词失败（重试 {重试次数} 次后）：{last_error}。"
                f"模型原始输出片段：{snippet}"
            )
        finally:
            if server is not None:
                server.release()


QWEN4_NODE_CLASS_MAPPINGS = {
    "Qwen4StrataPromptOptimizer": Qwen4StrataPromptOptimizer,
}
QWEN4_NODE_DISPLAY_NAME_MAPPINGS = {
    "Qwen4StrataPromptOptimizer": "Qwen4 Strata 提示词优化器（通用）",
}

__all__ = [
    "Qwen4StrataPromptOptimizer",
    "QWEN4_NODE_CLASS_MAPPINGS",
    "QWEN4_NODE_DISPLAY_NAME_MAPPINGS",
]
