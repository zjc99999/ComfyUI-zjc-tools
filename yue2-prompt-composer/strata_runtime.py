r"""Qwen4 Strata（本机便携版）运行时桥接。

把便携包（Qwen4-Universal-Portable）当作一个外部推理服务使用：
- 用便携包自带的 `core\Launcher.ps1` 按需启动/停止（支持多模型：`-ModelId` + `-ProfileId`）；
- 走它自己的 OpenAI 兼容端点 `POST /v1/chat/completions`；
- 调用前清理 ComfyUI 的显存与内存（便携启动器要求 GPU 空闲 > 1500 MiB 才肯启动）；
- 调用后 `POST /unload` 释放引擎显存/内存，端口进程保留（下次请求自动重载）。

不复制权重、不改引擎、不重新打包。模型与档位从 `config\models.json` 读取
（旧版单模型包回退到 `config\model.json`）；默认档位仍为 `64k-df2`。
"""
from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

LOGGER = logging.getLogger("ComfyUI.Qwen4Strata")

DEFAULT_TOOLKIT = r"D:\Ai\Qwen4-Universal-Portable"
DEFAULT_PROFILE = "64k-df2"
FOLLOW_DEFAULT = "跟随便携版默认"

BACKEND_EMBEDDED = "ComfyUI 内嵌（llama-cpp-python）"
BACKEND_SERVER = "外部 llama.cpp（llama-server.exe）"
BACKEND_STRATA = "Qwen4 Strata（本机便携版）"
BACKENDS = (BACKEND_EMBEDDED, BACKEND_SERVER, BACKEND_STRATA)
# 旧版下拉值（兼容已保存的工作流）
BACKEND_LEGACY = "llama.cpp（原）"
BACKEND_AUTO = "自动（优先外部 llama.cpp）"

# OpenAI /v1/chat/completions 的 response_format: json_schema 结构（根必须是 object）。
SCHEMA_YUE2 = {
    "type": "object",
    "properties": {
        "style": {"type": "string"},
        "lyrics": {"type": "string"},
    },
    "required": ["style", "lyrics"],
    "additionalProperties": False,
}
SCHEMA_ACE = {
    "type": "object",
    "properties": {
        "Caption": {"type": "string"},
        "Lyrics": {"type": "string"},
    },
    "required": ["Caption", "Lyrics"],
    "additionalProperties": False,
}
SCHEMA_ACE_CAPTION = {
    "type": "object",
    "properties": {
        "Caption": {"type": "string"},
    },
    "required": ["Caption"],
    "additionalProperties": False,
}


def is_strata_backend(value) -> bool:
    """判断节点上的『LLM后端』选项是否选中了 Qwen4 Strata。"""
    return str(value or "").strip().startswith("Qwen4 Strata")


def llama_backend_mode(value) -> str:
    """把『LLM后端』下拉值映射为 llama_runtime.LlamaServer 的 backend_mode。

    返回值："python"（ComfyUI 进程内 llama-cpp-python）、"server"（外部
    llama-server.exe）或 "auto"（旧值/未指定：优先外部，缺运行时回退内嵌）。
    """
    text = str(value or "").strip()
    if not text:
        return "auto"
    if text == BACKEND_EMBEDDED or text.startswith("ComfyUI 内嵌"):
        return "python"
    if text == BACKEND_SERVER or text.startswith("外部 llama.cpp"):
        return "server"
    if text == BACKEND_LEGACY or text.startswith("llama.cpp"):
        return "auto"
    return "auto"


def _read_json(path: Path) -> dict:
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _legacy_toolkit_fallback(path: Path) -> Path | None:
    """旧工作流保存的旧便携包目录（如 Qwen4-35B-GSQ-RCO-Portable）不存在时，
    自动查找同级的 Qwen4-Universal-Portable 或默认便携包。"""
    name = path.name.lower()
    if "qwen4" not in name or "portable" not in name:
        return None
    candidates = [path.parent / "Qwen4-Universal-Portable", Path(DEFAULT_TOOLKIT)]
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_dir() and (
            _catalog(candidate) or _read_json(candidate / "config" / "model.json")
        ):
            return candidate.resolve()
    return None


def toolkit_dir(value=None) -> Path:
    """返回规范化后的便携包目录；空白时使用默认路径。"""
    raw = str(value or "").strip() or DEFAULT_TOOLKIT
    path = Path(raw).expanduser()
    if not path.is_dir():
        fallback = _legacy_toolkit_fallback(path)
        if fallback is not None:
            LOGGER.warning(
                "旧版 Qwen4 Strata 便携包目录不存在：%s，自动改用 %s", path, fallback
            )
            return fallback
        raise RuntimeError(
            f"Qwen4 Strata 便携包目录不存在：{path}。"
            f"请检查节点上的『工具包目录』/『Strata工具包目录』设置。"
        )
    return path.resolve()


def _catalog(root: Path) -> dict:
    return _read_json(root / "config" / "models.json")


def _model_entries(root: Path) -> list[dict]:
    """读取新版多模型便携包的 config/models.json 模型列表。"""
    entries = _catalog(root).get("models")
    if isinstance(entries, dict):
        result = []
        for key, value in entries.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("id", key)
                if item.get("id"):
                    result.append(item)
        return result
    if isinstance(entries, list):
        return [item for item in entries if isinstance(item, dict) and item.get("id")]
    return []


def _has_model_catalog(root: Path) -> bool:
    return bool(_model_entries(root))


def _model_ids(root: Path) -> list[str]:
    ids: list[str] = []
    for entry in _model_entries(root):
        model_id = str(entry.get("id") or "").strip()
        if model_id and model_id not in ids:
            ids.append(model_id)
    return ids


def model_options(toolkit=None) -> list[str]:
    """便携包可选的模型 id 列表，末尾追加『跟随便携版默认』。"""
    try:
        root = toolkit_dir(toolkit)
    except RuntimeError:
        return [FOLLOW_DEFAULT]
    ids = _model_ids(root)
    if not ids:
        return [FOLLOW_DEFAULT]
    if FOLLOW_DEFAULT not in ids:
        ids.append(FOLLOW_DEFAULT)
    return ids


def default_model(toolkit=None) -> str:
    """节点下拉的默认模型：last_model → default_model → 首个模型。"""
    try:
        root = toolkit_dir(toolkit)
    except RuntimeError:
        return FOLLOW_DEFAULT
    ids = _model_ids(root)
    if not ids:
        return FOLLOW_DEFAULT
    settings = _read_json(root / "config" / "launcher.settings.json")
    for candidate in (
        settings.get("last_model"),
        settings.get("default_model"),
        _catalog(root).get("default_model"),
    ):
        if candidate and str(candidate) in ids:
            return str(candidate)
    return ids[0]


def _effective_model(root: Path, model=None) -> str:
    """把节点模型选项解析成具体模型 id；旧版包返回空串（不传 -ModelId）。"""
    ids = _model_ids(root)
    if not ids:
        return ""
    raw = str(model or "").strip()
    if raw and raw != FOLLOW_DEFAULT:
        if raw not in ids:
            raise ValueError(
                f"未知的 Strata 模型：{raw}。可选：{', '.join(ids)}（或『{FOLLOW_DEFAULT}』）"
            )
        return raw
    settings = _read_json(root / "config" / "launcher.settings.json")
    for candidate in (
        settings.get("last_model"),
        settings.get("default_model"),
        _catalog(root).get("default_model"),
    ):
        if candidate and str(candidate) in ids:
            return str(candidate)
    return ids[0]


def _model_tiers(root: Path, model_id: str) -> list[str]:
    """某个模型可用的档位 id（按 models.json 的 tiers 顺序）。"""
    for entry in _model_entries(root):
        if str(entry.get("id")) != model_id:
            continue
        tiers: list[str] = []
        for tier in entry.get("tiers") or []:
            if not isinstance(tier, dict) or tier.get("available") is False:
                continue
            tid = str(tier.get("id") or "").strip()
            if tid and tid not in tiers:
                tiers.append(tid)
        return tiers
    return []


def tier_options(toolkit=None) -> list[str]:
    """便携包的全部可用档位 id（多模型取并集），末尾追加『跟随便携版默认』。"""
    try:
        root = toolkit_dir(toolkit)
    except RuntimeError:
        return [DEFAULT_PROFILE, FOLLOW_DEFAULT]
    tiers: list[str] = []
    if _has_model_catalog(root):
        for entry in _model_entries(root):
            for tier in entry.get("tiers") or []:
                if not isinstance(tier, dict) or tier.get("available") is False:
                    continue
                tid = str(tier.get("id") or "").strip()
                if tid and tid not in tiers:
                    tiers.append(tid)
    else:
        model = _read_json(root / "config" / "model.json")
        for tier in model.get("tiers") or []:
            if not isinstance(tier, dict):
                continue
            if tier.get("available") is False:
                continue
            tid = str(tier.get("id") or "").strip()
            if tid and tid not in tiers:
                tiers.append(tid)
    if not tiers:
        tiers = [DEFAULT_PROFILE]
    if FOLLOW_DEFAULT not in tiers:
        tiers.append(FOLLOW_DEFAULT)
    return tiers


def default_tier(toolkit=None) -> str:
    """默认档位：64k-df2（Q2 · 64K · DFlash2）。"""
    options = tier_options(toolkit)
    if DEFAULT_PROFILE in options:
        return DEFAULT_PROFILE
    return options[0]


def resolve_profile(toolkit: Path, profile, model=None) -> str:
    """把节点上的档位选项解析成实际的 profile id（支持按模型解析默认档位）。"""
    raw = str(profile or "").strip()
    if _has_model_catalog(toolkit):
        model_id = _effective_model(toolkit, model)
        valid = _model_tiers(toolkit, model_id)
        if not valid:
            valid = [v for v in tier_options(toolkit) if v != FOLLOW_DEFAULT]
        if not raw or raw == FOLLOW_DEFAULT:
            settings = _read_json(toolkit / "config" / "launcher.settings.json")
            per_model = settings.get("last_profile_by_model")
            if isinstance(per_model, dict):
                candidate = str(per_model.get(model_id) or "").strip()
                if candidate in valid:
                    return candidate
            if str(settings.get("last_model") or "") == model_id:
                candidate = str(settings.get("last_profile") or "").strip()
                if candidate in valid:
                    return candidate
            if str(settings.get("default_model") or "") == model_id:
                candidate = str(settings.get("default_profile") or "").strip()
                if candidate in valid:
                    return candidate
            for entry in _model_entries(toolkit):
                if str(entry.get("id")) == model_id:
                    candidate = str(entry.get("recommended_profile") or "").strip()
                    if candidate in valid:
                        return candidate
            return valid[0]
        if raw not in valid:
            raise ValueError(
                f"未知的 Strata 启动档位：{raw}（模型 {model_id}）。可选：{', '.join(valid)}"
            )
        return raw
    # 旧版单模型包（config/model.json）
    if not raw or raw == FOLLOW_DEFAULT:
        settings = _read_json(toolkit / "config" / "launcher.settings.json")
        raw = str(settings.get("default_profile") or "").strip() or DEFAULT_PROFILE
    valid = tier_options(toolkit)
    if raw not in valid:
        raise ValueError(
            f"未知的 Strata 启动档位：{raw}。可选：{', '.join(v for v in valid if v != FOLLOW_DEFAULT)}"
        )
    return raw


def _launcher(toolkit: Path) -> Path:
    path = toolkit / "core" / "Launcher.ps1"
    if not path.is_file():
        raise RuntimeError(f"找不到便携版启动器：{path}")
    return path


def _powershell() -> str:
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("powershell") or shutil.which("pwsh")
    if found:
        return found
    raise RuntimeError("找不到 PowerShell（Windows PowerShell 5.1 / pwsh），无法启动便携版 Qwen4 Strata")


def _parse_json_output(text: str) -> dict:
    """从启动器 stdout 里提取 JSON（Write-Host 可能先打印少量日志）。"""
    cleaned = (text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return {}
    candidates = [cleaned]
    lines = cleaned.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "{":
            candidates.append("\n".join(lines[index:]))
            break
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        candidates.append(cleaned[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    return {}


def _trim_working_set() -> None:
    """尽力用 Windows EmptyWorkingSet 裁剪当前（ComfyUI）进程内存工作集。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL
        psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
    except Exception:  # noqa: BLE001 - best effort only
        pass


def clear_comfy_resources() -> None:
    """用前清一次显存和内存：卸载 ComfyUI 模型、清 CUDA 缓存、裁剪工作集。"""
    try:
        import comfy.model_management as mm  # type: ignore

        try:
            mm.unload_all_models()
        except Exception:  # noqa: BLE001
            pass
        gc.collect()
        try:
            mm.soft_empty_cache(force=True)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001 - offline (no ComfyUI) test
        gc.collect()
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            try:
                torch.cuda.ipc_collect()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    _trim_working_set()


def schema_for_alias(alias: str) -> tuple[str, dict]:
    """按别名选择结构化输出契约（与 llama_runtime 的 GBNF 别名对应）。"""
    if str(alias or "") == "ace-composer":
        return "ace_composer", SCHEMA_ACE
    return "yue2_composer", SCHEMA_YUE2


def schema_for_grammar(alias: str, grammar: str | None) -> tuple[str, dict]:
    """把旧节点传入的 GBNF 映射为 json_schema 契约。"""
    text = str(grammar or "")
    if text:
        root_line = text.splitlines()[0] if text.strip() else ""
        has_caption = "Caption" in root_line
        has_lyrics = "Lyrics" in root_line
        has_style = "style" in root_line
        if has_caption and has_lyrics:
            return "ace_composer", SCHEMA_ACE
        if has_caption and not has_lyrics:
            return "ace_caption", SCHEMA_ACE_CAPTION
        if has_style:
            return "yue2_composer", SCHEMA_YUE2
    return schema_for_alias(alias)


class StrataServer:
    """一次节点调用的 Strata 会话：启服务 → 加载 → 请求 → 卸载。"""

    def __init__(
        self,
        toolkit=None,
        *,
        model=None,
        profile=DEFAULT_PROFILE,
        alias="yue2-composer",
        auto_start=True,
        unload_after=True,
        progress=None,
        schema=None,
        schema_name=None,
        schema_strict=True,
        startup_timeout=900.0,
        request_timeout=900.0,
    ) -> None:
        self.toolkit = toolkit_dir(toolkit)
        self.model_id = _effective_model(self.toolkit, model)
        self.profile = resolve_profile(self.toolkit, profile, model=self.model_id or None)
        settings = _read_json(self.toolkit / "config" / "launcher.settings.json")
        self.port = int(settings.get("port") or 8095)
        self.host = "127.0.0.1"
        self.base_url = f"http://{self.host}:{self.port}"
        self.alias = str(alias or "yue2-composer")
        self.auto_start = bool(auto_start)
        self.unload_after = bool(unload_after)
        self.progress = progress
        self.schema = schema
        self.schema_name = schema_name
        self.schema_strict = bool(schema_strict)
        self.startup_timeout = float(startup_timeout)
        self.request_timeout = float(request_timeout)
        self.model = ""
        self._started = False

    # ----- basic helpers -------------------------------------------------
    def _emit(self, message: str) -> None:
        LOGGER.info(message)
        if callable(self.progress):
            try:
                self.progress(message)
            except Exception:  # noqa: BLE001
                pass

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        token = os.environ.get("QWEN4_STRATA_API_KEY") or os.environ.get("STRATA_API_KEY") or ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, path: str, payload=None, timeout: float = 60.0):
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers=self._headers(),
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            message = detail
            try:
                parsed = json.loads(detail)
                err = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(err, dict):
                    message = str(err.get("message") or detail)
                elif err:
                    message = str(err)
            except ValueError:
                pass
            raise RuntimeError(f"Qwen4 Strata HTTP {error.code}（{path}）：{message}") from error
        except urllib.error.URLError as error:
            raise RuntimeError(
                f"无法连接 Qwen4 Strata 服务（{self.base_url}）：{getattr(error, 'reason', error)}"
            ) from error
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError as error:
            raise RuntimeError(f"Qwen4 Strata 返回了非 JSON 响应（{path}）：{raw[:300]}") from error

    def _health(self) -> dict | None:
        try:
            health = self._request("GET", "/health", timeout=5.0)
        except Exception:  # noqa: BLE001
            return None
        return health if isinstance(health, dict) and health.get("status") == "ok" else None

    def _wait_health(self, timeout: float = 120.0) -> dict | None:
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            health = self._health()
            if health is not None:
                return health
            time.sleep(0.5)
        return None

    def _instance_state(self) -> dict:
        return _read_json(self.toolkit / "state" / "instance.json")

    def _run_launcher(self, action: str, *, model: str | None = None, profile: str | None = None,
                      force: bool = False, timeout: float = 120.0) -> dict:
        command = [
            _powershell(), "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(_launcher(self.toolkit)),
            "-Action", action,
        ]
        if action in ("start", "restart") and model:
            command += ["-ModelId", model]
        if profile:
            command += ["-ProfileId", profile]
        if action in ("start", "restart"):
            command.append("-NoBrowser")
        if force:
            command.append("-Force")
        command.append("-Json")
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=float(timeout),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"便携版启动器 {action} 超时（{timeout:.0f}s）；请看 {self.toolkit / 'logs'} 下的最新日志"
            ) from error
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            tail = "\n".join(detail.splitlines()[-15:])
            raise RuntimeError(f"便携版启动器 {action} 失败（退出码 {completed.returncode}）：{tail}")
        parsed = _parse_json_output(completed.stdout)
        if not parsed:
            tail = "\n".join((completed.stdout or "").splitlines()[-5:])
            LOGGER.warning("[Qwen4 Strata] 启动器 %s 未返回可解析 JSON：%s", action, tail)
        return parsed

    def _resolve_model_id(self) -> str:
        try:
            models = self._request("GET", "/v1/models", timeout=15.0)
        except Exception:  # noqa: BLE001
            return ""
        data = models.get("data") if isinstance(models, dict) else None
        if not isinstance(data, list):
            return ""
        fallback = ""
        for item in data:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            arch = item.get("architecture") or {}
            mods = arch.get("output_modalities") if isinstance(arch, dict) else None
            if isinstance(mods, list) and "text" in mods:
                return str(item["id"])
            if not fallback:
                fallback = str(item["id"])
        return fallback

    # ----- lifecycle -----------------------------------------------------
    def start(self) -> "StrataServer":
        if self._started:
            return self
        self._emit("[Qwen4 Strata] 用前清理 ComfyUI 显存与内存…")
        clear_comfy_resources()

        health = self._health()
        if health is not None:
            state = self._instance_state()
            running_profile = str(state.get("profile") or "").strip()
            running_model = str(state.get("model_id") or "").strip()
            profile_changed = bool(running_profile and running_profile != self.profile)
            model_changed = bool(self.model_id and running_model and running_model != self.model_id)
            if profile_changed or model_changed:
                if not self.auto_start:
                    raise RuntimeError(
                        f"Qwen4 Strata 正在运行（模型 {running_model or '未知'} / 档位 {running_profile or '未知'}），"
                        f"与请求的（模型 {self.model_id or '默认'} / 档位 {self.profile}）不同；"
                        "启用『自动启动』后节点会自动停服并切换到所选模型/档位。"
                    )
                self._emit(
                    f"[Qwen4 Strata] 当前运行（模型 {running_model or '未知'} / 档位 {running_profile or '未知'}），"
                    f"切换到（模型 {self.model_id or '默认'} / 档位 {self.profile}）…"
                )
                self._run_launcher("stop", force=True, timeout=120.0)
                health = None

        if health is None:
            if not self.auto_start:
                raise RuntimeError(
                    f"Qwen4 Strata（便携版）未运行（{self.base_url}），且节点未启用自动启动。"
                    f"请先手动启动模型 {self.model_id or '默认'} / 档位 {self.profile}，或勾选自动启动。"
                )
            self._emit(
                f"[Qwen4 Strata] 启动便携版（模型 {self.model_id or '默认'}，档位 {self.profile}，端口 {self.port}）；"
                "首次加载引擎可能需要 1~3 分钟…"
            )
            result = self._run_launcher(
                "start", model=self.model_id or None, profile=self.profile,
                force=False, timeout=self.startup_timeout
            )
            if not self._wait_health(timeout=120.0):
                raise RuntimeError(
                    f"便携版启动器已返回（{str(result)[:200]}），但 {self.base_url}/health 仍未就绪；"
                    f"请看 {self.toolkit / 'logs'} 下的最新日志"
                )
            self._emit("[Qwen4 Strata] 便携版服务已就绪")
        else:
            self._emit(
                f"[Qwen4 Strata] 便携版服务已在运行（模型 {self.model_id or '默认'}，档位 {self.profile}）"
            )

        self.model = self._resolve_model_id()
        health = self._health() or {}
        if not health.get("loaded"):
            self._emit("[Qwen4 Strata] 正在加载模型引擎…")
            try:
                self._request("POST", "/load", {}, timeout=self.startup_timeout)
            except Exception as error:  # noqa: BLE001
                raise RuntimeError(f"Qwen4 Strata 模型加载失败：{error}") from error
            self._emit("[Qwen4 Strata] 模型引擎已加载")
        self._started = True
        return self

    def release(self) -> None:
        """用后卸载引擎（保留便携版 HTTP 服务进程，下次请求自动重载）。"""
        if not self._started:
            return
        self._started = False
        if not self.unload_after:
            self._emit("[Qwen4 Strata] 已保留引擎（未开启用后卸载）")
            return
        self._emit("[Qwen4 Strata] 用后卸载模型引擎，释放显存/内存…")
        last_error = None
        for _ in range(5):
            try:
                health = self._health()
                if not health or not health.get("loaded"):
                    return
                result = self._request("POST", "/unload", {}, timeout=120.0)
                LOGGER.info("[Qwen4 Strata] /unload 返回：%s", result)
                if (result.get("status") if isinstance(result, dict) else None) != "busy":
                    return
            except Exception as error:  # noqa: BLE001
                last_error = error
                if "HTTP 409" not in str(error):
                    break
            time.sleep(1.0)
        # 卸载失败（例如仍被占用）时，退而完整停止服务以归还 GPU。
        try:
            LOGGER.warning("[Qwen4 Strata] /unload 未能完成（%s），改用便携版 stop -Force", last_error)
            self._run_launcher("stop", force=True, timeout=120.0)
        except Exception as stop_error:  # noqa: BLE001
            LOGGER.error("[Qwen4 Strata] 用后释放失败：%s", stop_error)

    def stop(self) -> None:
        """完整停止便携版服务（不常用；节点默认只做用后卸载）。"""
        self.release()
        try:
            self._run_launcher("stop", force=True, timeout=120.0)
        except Exception as error:  # noqa: BLE001
            LOGGER.warning("[Qwen4 Strata] 停止服务失败：%s", error)

    # ----- inference -----------------------------------------------------
    def chat(
        self,
        messages: list[dict],
        *,
        seed: int,
        max_tokens: int,
        temperature: float,
        top_p: float = 0.8,
        top_k: int = 20,
        min_p: float = 0.0,
        presence_penalty: float = 0.0,
        repeat_penalty: float = 1.0,
        grammar: str | None = None,
        schema: dict | None = None,
        schema_name: str | None = None,
        schema_strict: bool | None = None,
    ) -> tuple[str, dict]:
        if not self._started:
            self.start()
        name, default_schema = schema_for_grammar(self.alias, grammar)
        if self.schema is not None:
            default_schema = self.schema
            name = self.schema_name or name
        chosen_schema = schema if schema is not None else default_schema
        chosen_name = schema_name or (self.schema_name if self.schema is not None else None) or name
        strict = self.schema_strict if schema_strict is None else bool(schema_strict)

        payload = {
            "model": self.model or self.alias,
            "messages": messages,
            "seed": int(seed) % 0xFFFFFFFF,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": float(top_p),
            "stream": False,
            # Qwen4 方言：思考模式默认 high；这里显式关闭思考，避免 think 占用 token。
            "chat_template_kwargs": {"enable_thinking": False, "preserve_thinking": False},
        }
        if chosen_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": chosen_name or "response",
                    "schema": chosen_schema,
                    "strict": bool(strict),
                },
            }
        response = self._request("POST", "/v1/chat/completions", payload, timeout=self.request_timeout)
        try:
            content = response["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as error:
            raise RuntimeError(f"Qwen4 Strata 返回格式异常：{str(response)[:500]}") from error
        return str(content).strip(), (response.get("usage") or {})
