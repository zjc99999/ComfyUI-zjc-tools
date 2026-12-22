"""ACE 提示词合成器（Ubuntu 本机版）。

复用 Windows 版 ``AceMusicPromptComposer`` 的提示词构建、JSON 校验、原歌词约束与
重试逻辑，只把引擎连接层换成本机 Ubuntu 可用的三种方式：

* ``ComfyUI 内嵌（llama-cpp-python）``：沿用 ``YuE2PromptComposer._acquire`` 的进程内
  llama-cpp-python 后端；
* ``外部 llama.cpp（LMR 启动）``：通过本地 LMR（local-models-router）项目的
  ``LlamaRouterManager`` 启动 llama-server 路由并加载所选 GGUF 模型；
* ``Qwen4 Strata（LMR 启动）``：通过 LMR 的 ``Gateway.ensure_route`` 启动所选的
  strata 路由，再走其 OpenAI 兼容端点。

该模块不修改 ``nodes.py`` / ``strata_runtime.py`` 中任何 Windows 节点代码，仅新增
节点并在 ``__init__.py`` 中追加映射。
"""
from __future__ import annotations

import copy
import importlib
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import composer, strata_runtime
from .llama_runtime import (
    ACE_MODEL_ALIAS,
    JSON_GRAMMAR_ACE_CAPTION,
    NO_VISION,
    grammar_for_alias,
    model_options,
    normalize_llama_params,
    release_resources,
    resolve_model,
)
from .nodes import (
    AceMusicPromptComposer,
    YuE2PromptComposer,
    _debug_ace_output,
    _image_to_data_url,
)

LOGGER = logging.getLogger("ComfyUI.AceMusicPromptComposerUbuntu")

BACKEND_EMBEDDED = "ComfyUI 内嵌（llama-cpp-python）"
BACKEND_EXTERNAL_LLAMA = "外部 llama.cpp（LMR 启动）"
BACKEND_LMR_STRATA = "Qwen4 Strata（LMR 启动）"
UBUNTU_BACKENDS = (BACKEND_EMBEDDED, BACKEND_EXTERNAL_LLAMA, BACKEND_LMR_STRATA)

DEFAULT_LMR_DIR = os.environ.get(
    "LMR_PROJECT_DIR", "/home/zhan/projects/dsh/ubuntuSet/local-models-router"
)

_LMR_IMPORT_LOCK = threading.RLock()
_LOADED_LMR_ROOT: str | None = None
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _HttpError(RuntimeError):
    """HTTP 请求失败，附带状态码（供 /unload 的 409 busy 重试判断）。"""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def _http_json(method: str, url: str, payload=None, timeout: float = 30.0):
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with _NO_PROXY_OPENER.open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:800]
        except Exception:  # noqa: BLE001
            pass
        raise _HttpError(
            f"{method} {url} 失败：HTTP {exc.code} {detail or exc.reason}", exc.code
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise _HttpError(f"{method} {url} 请求失败：{exc}") from exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise _HttpError(f"{method} {url} 返回了非 JSON 内容：{raw[:300]}") from exc


def _lmr_dir(value=None) -> Path:
    text = str(value or "").strip()
    if not text:
        text = DEFAULT_LMR_DIR
    return Path(text).expanduser()


def _import_lmr(lmr_dir):
    """把指定 LMR 项目目录放进 sys.path 并导入所需模块（LMR 仅依赖标准库）。"""
    global _LOADED_LMR_ROOT
    root = str(_lmr_dir(lmr_dir).resolve())
    if not Path(root).is_dir():
        raise RuntimeError(f"LMR 项目目录不存在：{root}")
    with _LMR_IMPORT_LOCK:
        if _LOADED_LMR_ROOT != root:
            if _LOADED_LMR_ROOT is not None:
                for name in list(sys.modules):
                    if name == "lmr" or name.startswith("lmr."):
                        del sys.modules[name]
            if root in sys.path:
                sys.path.remove(root)
            sys.path.insert(0, root)
            _LOADED_LMR_ROOT = root
        config = importlib.import_module("lmr.config")
        llama_router = importlib.import_module("lmr.llama_router")
        gateway = importlib.import_module("lmr.gateway")
        discovery = importlib.import_module("lmr.discovery")
        return config, llama_router, gateway, discovery


def _preset_model_ids(preset_path: Path) -> list[str]:
    ids: list[str] = []
    try:
        text = preset_path.read_text(encoding="utf-8-sig")
    except OSError:
        return ids
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]") and len(stripped) > 2:
            mid = stripped[1:-1].strip()
            if mid and mid not in ids:
                ids.append(mid)
    return ids


def _is_mmproj_name(name: str) -> bool:
    low = str(name or "").lower()
    return low.startswith("mmproj") or "-mmproj" in low or "mmproj-" in low


def _list_lmr_external_models(lmr_dir=None) -> list[str]:
    try:
        cfg, lr_mod, _gw, disc = _import_lmr(lmr_dir)
        ids = _preset_model_ids(cfg.data_dir() / "llama-router-preset.ini")
        if not ids:
            settings = cfg.load_config()
            section = settings.get("llama_router") or {}
            roots = section.get("models_roots") or (
                settings.get("settings", {}).get("model_roots") or []
            )
            infos = disc.scan_models([r for r in roots if r], extensions={".gguf"}, max_depth=6)
            for info in infos:
                path = Path(str(info.get("path") or ""))
                if _is_mmproj_name(path.name):
                    continue
                mid = lr_mod._slug(path.stem)
                if mid not in ids:
                    ids.append(mid)
        return ids
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("[ACE提示词-Ubuntu] 读取 LMR 外部模型列表失败：%s", exc)
        return []


def _list_lmr_strata_routes(lmr_dir=None) -> list[str]:
    try:
        cfg, _lr, _gw, _disc = _import_lmr(lmr_dir)
        settings = cfg.load_config()
        routes: list[str] = []
        for route in settings.get("routes") or []:
            if not isinstance(route, dict):
                continue
            if str(route.get("engine") or "").strip().lower() != "strata":
                continue
            rid = str(route.get("id") or route.get("name") or "").strip()
            if rid and rid not in routes:
                routes.append(rid)
        return routes
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("[ACE提示词-Ubuntu] 读取 LMR Strata 路由列表失败：%s", exc)
        return []


def _find_lmr_route(settings: dict, route_id: str) -> dict | None:
    key = str(route_id or "").strip()
    for route in settings.get("routes") or []:
        if not isinstance(route, dict):
            continue
        if key and key in (str(route.get("id") or ""), str(route.get("name") or "")):
            return route
    return None


def _resolve_strata_model_id(base_url: str, fallback: str) -> str:
    try:
        models = _http_json("GET", base_url + "/v1/models", timeout=15.0)
    except Exception:  # noqa: BLE001
        return fallback
    data = models.get("data") if isinstance(models, dict) else None
    if not isinstance(data, list):
        return fallback
    for item in data:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        arch = item.get("architecture") or {}
        mods = arch.get("output_modalities") if isinstance(arch, dict) else None
        if isinstance(mods, list) and "text" in mods:
            return str(item["id"])
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            return str(item["id"])
    return fallback


class _LmrLlamaSession:
    """一次外部 llama.cpp（LMR 启动的 llama-server 路由）会话。"""

    def __init__(self, lmr_dir, model_id, *, auto_start=True, release_after=True, progress=None):
        self.lmr_dir = lmr_dir
        self.model_id = str(model_id or "").strip()
        self.auto_start = bool(auto_start)
        self.release_after = bool(release_after)
        self._progress = progress or (lambda message: LOGGER.info("%s", message))
        self.lr = None
        self.gateway = None
        self.started_router = False
        self.backend_port = 0
        self._started = False
        self._loaded = False

    def start(self):
        cfg, lr_mod, gw_mod, _disc = _import_lmr(self.lmr_dir)
        settings = cfg.load_config()
        section = settings.get("llama_router") or {}
        if not section.get("enabled", True):
            raise RuntimeError("LMR 配置中未启用 llama_router（config.json → llama_router.enabled=false）")
        self.lr = lr_mod.LlamaRouterManager(section)
        self.gateway = gw_mod.Gateway()

        if not self.lr.is_running():
            if not self.auto_start:
                raise RuntimeError(
                    f"LMR llama.cpp 路由未运行（{self.lr.base_url}），且未开启『LMR自动启动』；"
                    "请先在 LMR 中启动 llama 路由或勾选自动启动。"
                )
            self._progress(f"正在启动 LMR llama.cpp 路由（端口 {self.lr.port}）…")
            result = self.lr.start()
            if not isinstance(result, dict) or not result.get("ok"):
                error = result.get("error") if isinstance(result, dict) else result
                log_path = result.get("log") if isinstance(result, dict) else ""
                raise RuntimeError(
                    f"LMR llama.cpp 路由启动失败：{error}；日志：{log_path or '见 LMR data/logs/llama-router.log'}"
                )
            self.started_router = True
            self._progress("LMR llama.cpp 路由已启动")
        else:
            self._progress(f"LMR llama.cpp 路由已在运行（{self.lr.base_url}）")

        try:
            models = self.lr.list_models()
            ids = [str(m.get("id")) for m in models if isinstance(m, dict) and m.get("id")]
            if self.model_id not in ids:
                raise RuntimeError(
                    f"LMR llama 路由中未找到模型 {self.model_id!r}；"
                    f"可用模型：{', '.join(ids[:12]) or '<空>'}。"
                    "请检查 LMR外部模型 / LMR项目目录（模型 ID 由 GGUF 文件名经 LMR _slug 生成）。"
                )
            # 与 LMR gateway.proxy 的 llama 分支一致：加载 llama 模型前先释放其它引擎占用的显存。
            with self.gateway._lock:
                self.gateway._free_engines(keep="llama")
            self._progress(f"正在通过 LMR llama 路由加载外部模型：{self.model_id}（首次加载可能较久）…")
            result = self.lr.load_model(self.model_id)
            if not isinstance(result, dict) or not result.get("ok"):
                error = result.get("error") if isinstance(result, dict) else result
                raise RuntimeError(f"LMR 加载外部模型 {self.model_id} 失败：{error}")
            backend_port = result.get("backend_port")
            if not backend_port:
                raise RuntimeError(
                    f"LMR 已接受 {self.model_id} 的加载请求，但未返回 backend_port（{result.get('warning') or '仍在加载'}）；"
                    "请稍后重试或查看 LMR 日志。"
                )
            self.backend_port = int(backend_port)
            self._loaded = True
            self._started = True
            self._progress(
                f"外部 llama 模型已就绪：{self.model_id} @ 127.0.0.1:{self.backend_port}"
            )
            return self
        except Exception:
            try:
                if self.started_router and self.lr is not None:
                    self.lr.stop()
            except Exception as stop_exc:  # noqa: BLE001
                LOGGER.warning("[ACE提示词-Ubuntu] 启动失败后停止 llama 路由时出错：%s", stop_exc)
            raise

    def chat(self, messages, *, seed, max_tokens, temperature, grammar=None):
        payload = {
            "model": self.model_id,
            "messages": messages,
            "seed": int(seed) % 0xFFFFFFFF,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 0.0,
            "repeat_penalty": 1.0,
            "chat_template_kwargs": {"enable_thinking": False, "preserve_thinking": False},
            "grammar": grammar or grammar_for_alias(ACE_MODEL_ALIAS),
        }
        url = f"http://127.0.0.1:{self.backend_port}/v1/chat/completions"
        data = _http_json("POST", url, payload, timeout=900.0)
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"llama.cpp 返回格式异常：{str(data)[:500]}") from exc
        return str(content).strip(), (data.get("usage") or {})

    def release(self):
        if not self._started:
            return
        self._started = False
        if not self._loaded:
            return
        self._loaded = False
        if not self.release_after:
            LOGGER.info(
                "[ACE提示词-Ubuntu] 已保留 LMR 外部模型 %s（未开启『LMR用后释放』）",
                self.model_id,
            )
            return
        try:
            result = self.lr.unload_model(self.model_id)
            LOGGER.info("[ACE提示词-Ubuntu] 已释放 LMR 外部模型 %s：%s", self.model_id, result)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "[ACE提示词-Ubuntu] 卸载 LMR 外部模型 %s 失败：%s（LMR 路由会继续运行）",
                self.model_id,
                exc,
            )


class _LmrStrataSession:
    """一次 Qwen4 Strata（LMR 启动的路由）会话。"""

    def __init__(self, lmr_dir, route_id, *, auto_start=True, release_after=True, progress=None):
        self.lmr_dir = lmr_dir
        self.route_id = str(route_id or "").strip()
        self.auto_start = bool(auto_start)
        self.release_after = bool(release_after)
        self._progress = progress or (lambda message: LOGGER.info("%s", message))
        self.cfg = None
        self.gateway = None
        self.route = None
        self.rid = ""
        self.port = 0
        self.base_url = ""
        self.model = ""
        self.preexisting = False
        self._started = False

    def _health(self, timeout: float = 5.0):
        try:
            return _http_json("GET", self.base_url + "/health", timeout=timeout)
        except Exception:  # noqa: BLE001
            return None

    def _health_ok(self) -> bool:
        try:
            request = urllib.request.Request(self.base_url + "/health", method="GET")
            with _NO_PROXY_OPENER.open(request, timeout=2.0) as response:
                return 200 <= int(response.status) < 300
        except Exception:  # noqa: BLE001
            return False

    def _stop_started_route(self) -> None:
        if self.gateway is None or not self.rid:
            return
        try:
            with self.gateway._lock:
                self.gateway.pm.stop(self.rid)
                if getattr(self.gateway, "_active", None) == self.rid:
                    self.gateway._active = None
                self.cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("[ACE提示词-Ubuntu] 停止 LMR Strata 路由 %s 时出错：%s", self.rid, exc)

    def start(self):
        cfg, _lr_mod, gw_mod, _disc = _import_lmr(self.lmr_dir)
        self.cfg = cfg
        settings = cfg.load_config()
        route = _find_lmr_route(settings, self.route_id)
        if route is None:
            available = _list_lmr_strata_routes(self.lmr_dir)
            raise RuntimeError(
                f"LMR 配置中未找到 Strata 路由 {self.route_id!r}；可用路由：{', '.join(available) or '<空>'}"
            )
        engine = str(route.get("engine") or "").strip().lower()
        if engine != "strata":
            raise RuntimeError(f"LMR 路由 {self.route_id!r} 的引擎是 {engine!r}，不是 strata")
        self.route = route
        self.rid = str(route.get("id") or route.get("name") or self.route_id)
        self.port = int(route.get("port") or 0)
        if self.port <= 0:
            raise RuntimeError(f"LMR Strata 路由 {self.rid!r} 没有配置端口")
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.gateway = gw_mod.Gateway()

        self.preexisting = self._health_ok()
        if not self.preexisting:
            if not self.auto_start:
                raise RuntimeError(
                    f"LMR Strata 路由 {self.rid} 未运行（{self.base_url}），且未开启『LMR自动启动』；"
                    "请先在 LMR 中启动该路由或勾选自动启动。"
                )
            self._progress(
                f"正在启动 LMR Strata 路由 {self.rid}（端口 {self.port}；首次加载引擎可能需要 1~3 分钟）…"
            )
            try:
                self.gateway.ensure_route(route)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"LMR Strata 路由 {self.rid} 启动失败：{exc}") from exc
            self._progress("LMR Strata 服务已就绪")
        else:
            self._progress(f"LMR Strata 路由 {self.rid} 已在运行（{self.base_url}）")

        try:
            health = self._health()
            if isinstance(health, dict) and health.get("loaded") is False:
                self._progress("Strata 服务已就绪，正在加载模型引擎…")
                _http_json("POST", self.base_url + "/load", {}, timeout=900.0)
                self._progress("Strata 模型引擎已加载")
            fallback = str(route.get("name") or self.rid)
            self.model = _resolve_strata_model_id(self.base_url, fallback)
            self._started = True
            return self
        except Exception:
            if not self.preexisting:
                self._stop_started_route()
            raise

    def chat(
        self,
        messages,
        *,
        seed,
        max_tokens,
        temperature,
        grammar=None,
        top_p: float = 0.8,
        schema=None,
        schema_name=None,
        schema_strict: bool = True,
    ):
        name, default_schema = strata_runtime.schema_for_grammar(ACE_MODEL_ALIAS, grammar)
        chosen_schema = schema if schema is not None else default_schema
        chosen_name = schema_name or name
        payload = {
            "model": self.model or self.route.get("name") or self.rid,
            "messages": messages,
            "seed": int(seed) % 0xFFFFFFFF,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": float(top_p),
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False, "preserve_thinking": False},
        }
        if chosen_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": chosen_name or "response",
                    "schema": chosen_schema,
                    "strict": bool(schema_strict),
                },
            }
        url = self.base_url + "/v1/chat/completions"
        data = _http_json("POST", url, payload, timeout=900.0)
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Qwen4 Strata 返回格式异常：{str(data)[:500]}") from exc
        return str(content).strip(), (data.get("usage") or {})

    def release(self):
        if not self._started:
            return
        self._started = False
        if not self.release_after:
            LOGGER.info(
                "[ACE提示词-Ubuntu] 已保留 LMR Strata 路由 %s 的引擎（未开启『LMR用后释放』）",
                self.rid,
            )
            return
        last_error = None
        for _ in range(5):
            try:
                health = self._health(timeout=5.0)
                if isinstance(health, dict) and health.get("loaded") is False:
                    LOGGER.info("[ACE提示词-Ubuntu] Strata 引擎已处于未加载状态")
                    return
                result = _http_json("POST", self.base_url + "/unload", {}, timeout=120.0)
                LOGGER.info("[ACE提示词-Ubuntu] Strata /unload 返回：%s", result)
                if not (isinstance(result, dict) and str(result.get("status")) == "busy"):
                    return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if getattr(exc, "status", None) == 409:
                    time.sleep(1.0)
                    continue
                break
        if not self.preexisting:
            LOGGER.warning(
                "[ACE提示词-Ubuntu] Strata /unload 未完成（%s），停止本次由 LMR 启动的路由 %s 以释放显存",
                last_error,
                self.rid,
            )
            self._stop_started_route()
        else:
            LOGGER.warning(
                "[ACE提示词-Ubuntu] Strata /unload 未完成（%s）；路由 %s 在本次执行前已在运行，未强制停止",
                last_error,
                self.rid,
            )


def _backend_kind(value) -> str:
    text = str(value or "").strip()
    if text == BACKEND_EMBEDDED or text.startswith("ComfyUI 内嵌"):
        return "embedded"
    if text == BACKEND_EXTERNAL_LLAMA or text.startswith("外部 llama.cpp"):
        return "external"
    if text == BACKEND_LMR_STRATA or text.startswith("Qwen4 Strata"):
        return "strata"
    raise ValueError(
        f"不支持的 LLM后端：{value!r}；可选：{', '.join(UBUNTU_BACKENDS)}"
    )


class AceMusicPromptComposerUbuntu:
    """ACE 提示词合成器（Ubuntu）：支持内嵌 llama、LMR 外部 llama 与 LMR Strata。"""

    DESCRIPTION = (
        "ACE 提示词合成器（Ubuntu 本机版）：与 Windows 版 AceMusicPromptComposer 相同的\n"
        "提示词/校验/重试逻辑，引擎改为本机 Ubuntu 可用方式：\n"
        "① ComfyUI 内嵌 llama-cpp-python（使用上面的 llm_model / 自定义LLM路径）；\n"
        "② 外部 llama.cpp：由 LMR 项目启动/加载 llama-server 路由（使用 LMR外部模型）；\n"
        "③ Qwen4 Strata：由 LMR 项目启动所选 strata 路由（使用 LMR_Strata路由）。\n"
        "LMR 默认目录 /home/zhan/projects/dsh/ubuntuSet/local-models-router，可在 LMR项目目录 修改；\n"
        "外部的两个后端会按 LMR 单引擎策略在加载前释放其它 LMR 引擎占用的显存。\n"
        "Windows 版 ACE 节点保持不变，继续独立存在。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        schema = copy.deepcopy(AceMusicPromptComposer.INPUT_TYPES())
        optional = schema.setdefault("optional", {})
        optional["LLM后端"] = (
            list(UBUNTU_BACKENDS),
            {
                "default": BACKEND_EMBEDDED,
                "tooltip": (
                    "内嵌：ComfyUI 进程内 llama-cpp-python，使用 llm_model/自定义LLM路径；"
                    "外部 llama.cpp：通过 LMR 启动/加载 llama 路由，使用 LMR外部模型；"
                    "Qwen4 Strata：通过 LMR 启动所选 Strata 路由，使用 LMR_Strata路由。"
                ),
            },
        )
        for key in (
            "Strata工具包目录",
            "Strata启动档位",
            "Strata自动启动",
            "Strata用后卸载",
        ):
            optional.pop(key, None)

        lmr_dir = str(_lmr_dir(None))
        external_models = _list_lmr_external_models(None)
        if not external_models:
            external_models = ["<未找到 LMR 外部 GGUF 模型>"]
        strata_routes = _list_lmr_strata_routes(None)
        if not strata_routes:
            strata_routes = ["<未找到 LMR Strata 路由>"]
        optional.update(
            {
                "LMR项目目录": (
                    "STRING",
                    {
                        "default": lmr_dir,
                        "tooltip": "local-models-router 项目目录（含 lmr 包与 data/config.json）。默认值为本机已安装目录。",
                    },
                ),
                "LMR外部模型": (
                    external_models,
                    {
                        "default": external_models[0],
                        "tooltip": "外部 llama.cpp 后端使用的 LMR 模型 ID（由 LMR 根据 GGUF 文件名生成）。",
                    },
                ),
                "LMR_Strata路由": (
                    strata_routes,
                    {
                        "default": strata_routes[0],
                        "tooltip": "Qwen4 Strata 后端使用的 LMR Strata 路由 id。",
                    },
                ),
                "LMR自动启动": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "tooltip": "外部 llama / Strata 引擎未运行时由节点通过 LMR 自动启动；关闭后需先手动启动对应服务。",
                    },
                ),
                "LMR用后释放": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "tooltip": (
                            "外部 llama：用后卸载本次加载的模型（路由进程保留）；Strata：用后调用 /unload 卸载引擎"
                            "（释放显存，原已运行的路由不强制停止）。"
                        ),
                    },
                ),
                "自定义LMR外部模型ID": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "可选手填：覆盖 LMR外部模型 组合框（LMR项目目录 改动时组合框可能未刷新）。",
                    },
                ),
                "自定义LMR_Strata路由ID": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "可选手填：覆盖 LMR_Strata路由 组合框（LMR项目目录 改动时组合框可能未刷新）。",
                    },
                ),
            }
        )
        return schema

    RETURN_TYPES = ("STRING", "STRING", "FLOAT")
    RETURN_NAMES = ("Caption", "Lyrics", "时长")
    FUNCTION = "compose"
    CATEGORY = "ace tools"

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
        LLM后端=BACKEND_EMBEDDED,
        LMR项目目录=DEFAULT_LMR_DIR,
        LMR外部模型="",
        LMR_Strata路由="",
        LMR自动启动=True,
        LMR用后释放=True,
        自定义LMR外部模型ID="",
        自定义LMR_Strata路由ID="",
    ):
        started_at = time.time()
        backend_kind = _backend_kind(LLM后端)
        LOGGER.info(
            "[ACE提示词-Ubuntu] ===== 开始执行 ACE 提示词合成 =====\n"
            "  制作类型=%s | 歌词语言=%s | 目标时长=%ss | max_tokens=%s | temperature=%s | 重试次数=%s | 后端=%s",
            制作类型,
            歌词语言,
            目标时长秒,
            max_tokens,
            temperature,
            重试次数,
            LLM后端,
        )
        idea = str(总体思路 or "").strip()
        if not idea:
            raise ValueError("请先写总体思路")
        base_idea = idea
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
            LOGGER.info(
                "[ACE提示词-Ubuntu] 纯音乐模式：不生成歌词，仅根据主题思想生成 ACE Caption | "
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
            LOGGER.info(
                "[ACE提示词-Ubuntu] 参考歌词模式：%s | 参考歌词 %d 字符 | 结构确认=%s | 严格约束=%s | 主题思想=%s",
                mode_desc,
                len(reference_lyrics),
                "是" if structure_confirmed else "否",
                "是" if strict else "否",
                (theme[:80] + ("…" if len(theme) > 80 else "")) if theme else "<未填写>",
            )
        else:
            LOGGER.info(
                "[ACE提示词-Ubuntu] 无参考歌词：%s | 主题思想=%s",
                "翻唱输出无标签纯歌词" if mode == "翻唱" else "歌曲创作按 ACE 模板生成标签化歌词",
                (theme[:80] + ("…" if len(theme) > 80 else "")) if theme else "<未填写>",
            )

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

        LOGGER.info(
            "[ACE提示词-Ubuntu] 提示词已构建：system %d 字符，user %d 字符 | 模型=%s",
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
            LOGGER.info("[ACE提示词-Ubuntu] %s", message)

        try:
            load_started = time.time()
            if backend_kind == "embedded":
                LOGGER.info(
                    "[ACE提示词-Ubuntu] 正在使用 ComfyUI 内嵌 llama-cpp-python 加载模型（模型：%s；首次加载可能需要 1~3 分钟，请耐心等待）…",
                    model_path,
                )
                server = YuE2PromptComposer._acquire(
                    model_path,
                    projector_path,
                    n_gpu_layers,
                    llama_params,
                    ACE_MODEL_ALIAS,
                    progress=_ace_progress,
                    backend_mode="python",
                )
            elif backend_kind == "external":
                model_id = str(自定义LMR外部模型ID or "").strip() or str(LMR外部模型 or "").strip()
                LOGGER.info(
                    "[ACE提示词-Ubuntu] 正在通过 LMR 启动/加载外部 llama.cpp 模型（模型：%s；项目目录：%s）…",
                    model_id,
                    _lmr_dir(LMR项目目录),
                )
                server = _LmrLlamaSession(
                    LMR项目目录,
                    model_id,
                    auto_start=bool(LMR自动启动),
                    release_after=bool(LMR用后释放),
                    progress=_ace_progress,
                )
                server.start()
            else:
                route_id = (
                    str(自定义LMR_Strata路由ID or "").strip()
                    or str(LMR_Strata路由 or "").strip()
                )
                LOGGER.info(
                    "[ACE提示词-Ubuntu] 正在通过 LMR 启动 Qwen4 Strata 路由（路由：%s；项目目录：%s）…",
                    route_id,
                    _lmr_dir(LMR项目目录),
                )
                server = _LmrStrataSession(
                    LMR项目目录,
                    route_id,
                    auto_start=bool(LMR自动启动),
                    release_after=bool(LMR用后释放),
                    progress=_ace_progress,
                )
                server.start()
            LOGGER.info(
                "[ACE提示词-Ubuntu] 模型已就绪（加载等待 %.1f 秒），开始生成 Caption/Lyrics",
                time.time() - load_started,
            )
            for attempt in range(int(重试次数) + 1):
                temp = temperature if attempt == 0 else min(1.0, temperature + 0.15)
                try:
                    LOGGER.info(
                        "[ACE提示词-Ubuntu] 第 %d/%d 次生成中（temperature=%.2f，max_tokens=%d，seed=%d）…",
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
                    LOGGER.info(
                        "[ACE提示词-Ubuntu] 第 %d 次模型原始输出（%d 字符）：\n%s",
                        attempt + 1,
                        len(text),
                        text[:2000],
                    )
                    if caption_only:
                        caption = composer.ace_validate_caption(
                            composer.ace_extract_json(text).get("Caption", ""), 制作类型
                        )
                        # 纯音乐：不生成歌词，也不沿用参考歌词；Lyrics 始终返回空字符串。
                        lyrics = ""
                        LOGGER.info(
                            "[ACE提示词-Ubuntu] 纯音乐生成成功：仅 Caption（%d 字符，英文器乐描述），"
                            "Lyrics 按规则返回空字符串，总耗时 %.1f 秒",
                            len(caption),
                            time.time() - started_at,
                        )
                        return (caption, lyrics, float(目标时长秒))
                    caption, lyrics = composer.ace_parse_and_validate(
                        text, 制作类型, require_structure=not plain_lyrics
                    )
                    if plain_lyrics:
                        lyrics = composer.lyrics_strip_structure(lyrics)
                    if 制作类型 == "歌曲创作" and not lyrics.strip():
                        raise ValueError(
                            "歌曲创作模式不允许空歌词：必须紧扣主题思想输出 ACE 结构标签歌词"
                            + (
                                "（按参考歌词结构对齐）"
                                if structure_confirmed
                                else "（按 ACE 歌曲创作模板自行设计结构标签）"
                            )
                        )
                    if 制作类型 == "翻唱" and not lyrics.strip():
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
                        LOGGER.info(
                            "[ACE提示词-Ubuntu] 第 %d 次输出与原歌词查重：三字片段重合 %.1f%%，最长相同片段 %d 字（%s）",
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
                            LOGGER.warning(
                                "[ACE提示词-Ubuntu] 宽松模式下输出与原歌词较相似（三字片段重合 %.0f%%），仅提醒不重试",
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
                                LOGGER.warning(
                                    "[ACE提示词-Ubuntu] 第 %d 次输出未对齐原歌词的%s：%s，"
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
                                LOGGER.warning(
                                    "[ACE提示词-Ubuntu] 参考歌词结构对齐仍存在偏差（%s）；"
                                    "重试次数已用完，保留当前带 ACE 结构标签的歌词返回"
                                    "（不会退化为无标签或空歌词）；参考模板摘要：%s",
                                    detail,
                                    metric_hint[:600],
                                )
                            else:
                                LOGGER.warning(
                                    "[ACE提示词-Ubuntu] 严格模式下纯歌词的%s仍未对齐（%s）；"
                                    "重试次数已用完，保留当前无结构纯歌词返回",
                                    scope_desc,
                                    detail,
                                )
                    word_lines = sum(
                        1
                        for line in lyrics.split("\n")
                        if line.strip() and not composer.ACE_LYRIC_TAG_RE.match(line.strip())
                    )
                    LOGGER.info(
                        "[ACE提示词-Ubuntu] 生成成功：Caption %d 字符，Lyrics %d 字符 / %d 句，总耗时 %.1f 秒",
                        len(caption),
                        len(lyrics),
                        word_lines,
                        time.time() - started_at,
                    )
                    return (caption, lyrics, float(目标时长秒))
                except Exception as exc:  # noqa: BLE001 - retry on any parse/validate error
                    last_error = exc
                    LOGGER.warning(
                        "[ACE提示词-Ubuntu] 第 %d/%d 次生成失败或需重试：%s",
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
                    elif 制作类型 == "歌曲创作" and "空歌词" in str(exc):
                        structure_rule = (
                            "Lyrics 必须按参考歌词结构对齐：段落标签、段落顺序、每段句数、每句字数都要符合参考模板，每句独占一行。"
                            if structure_confirmed
                            else "Lyrics 必须按 ACE 歌曲创作模板自行设计结构：输出带 [Verse]/[Chorus] 等 ACE 可识别结构标签（标签独占一行）的完整歌词，不得输出无标签纯歌词或空歌词。"
                        )
                        correction = (
                            "上一次输出违反了歌曲创作规则：Lyrics 不能为空，也不能只有结构标签。"
                            "请重新只输出一个 JSON 对象，" + structure_rule
                        )
                    elif 制作类型 == "翻唱" and "空歌词" in str(exc):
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
            LOGGER.error(
                "[ACE提示词-Ubuntu] 生成失败（重试 %d 次后仍未通过）：%s",
                重试次数,
                last_error,
            )
            raise RuntimeError(
                f"生成 Caption/Lyrics 失败（重试 {重试次数} 次后）：{last_error}。"
                f"模型原始输出片段：{snippet}"
            )
        finally:
            LOGGER.info(
                "[ACE提示词-Ubuntu] 执行结束，释放本地大模型资源（总耗时 %.1f 秒）…",
                time.time() - started_at,
            )
            try:
                if backend_kind == "embedded":
                    release_resources()
                elif server is not None:
                    server.release()
            except Exception as release_exc:  # noqa: BLE001
                LOGGER.warning("[ACE提示词-Ubuntu] 释放资源时出错：%s", release_exc)


ACE_UBUNTU_NODE_CLASS_MAPPINGS = {
    "AceMusicPromptComposerUbuntu": AceMusicPromptComposerUbuntu,
}
ACE_UBUNTU_NODE_DISPLAY_NAME_MAPPINGS = {
    "AceMusicPromptComposerUbuntu": "ACE 提示词合成器（Ubuntu）",
}

__all__ = [
    "AceMusicPromptComposerUbuntu",
    "ACE_UBUNTU_NODE_CLASS_MAPPINGS",
    "ACE_UBUNTU_NODE_DISPLAY_NAME_MAPPINGS",
]
