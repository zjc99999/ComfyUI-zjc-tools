"""Local llama.cpp runtime for the YuE2 / ACE prompt composers.

Reuses the already-installed llama-server.exe and GGUF files from the
qwen-h3-prompt custom node, but keeps its own process handle so the model can
be released immediately after the style/lyrics or ACE Caption/Lyrics are
produced (VRAM on the RTX 3060 12GB must be free before YuE2 / ACE starts).
"""
from __future__ import annotations

import gc
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import comfy.model_management
import folder_paths

NODE_ROOT = Path(__file__).resolve().parent
SOURCE_NODE_ROOT = NODE_ROOT.parent / "qwen-h3-prompt"
RUNTIME_CONFIG = SOURCE_NODE_ROOT / "runtime_config.json"
MODEL_ROOT = Path(folder_paths.models_dir) / "LLM"
SEARCH_ROOTS = [MODEL_ROOT / "Qwen3.8", MODEL_ROOT]
PATHS_CONFIG = NODE_ROOT / "model_paths.json"
EXE_CONFIG = NODE_ROOT / "llama_server_config.json"

NO_VISION = "none"
DEFAULT_LLM = "Qwen3.8-27B-GSQ-RCO-IQ3_XXS-mtp.gguf"
DEFAULT_MMPROJ = "mmproj-Qwen3.8-27B-GSQ-RCO-IQ3_XXS-mtp-BF16.gguf"
MODEL_ALIAS = "yue2-composer"
ACE_MODEL_ALIAS = "ace-composer"
LOCK = threading.RLock()

# GBNF grammars forcing the model to emit ONLY our two-field JSON object.
# Reasoning/thinking models (Qwen3.x, DeepSeek-R1 distill, etc.) would otherwise
# spend the whole max_tokens budget on a "thinking process" preamble and never
# reach the JSON. Constraining generation makes the JSON the very first token,
# in BOTH the llama-server mode and the in-process llama_cpp mode.
# YuE2 uses lower-case style/lyrics; ACE Music V1 Flash uses Caption/Lyrics.
JSON_GRAMMAR_YUE2 = r'''root ::= "{" ws "\"style\":" ws string ws "," ws "\"lyrics\":" ws string ws "}"
string ::= "\"" char* "\""
char ::= [^"\\] | "\\" (["\\/bfnrt] | "u" hex hex hex hex)
hex ::= [0-9a-fA-F]
ws ::= [ \t\r\n]*'''
JSON_GRAMMAR_ACE = r'''root ::= "{" ws "\"Caption\":" ws string ws "," ws "\"Lyrics\":" ws string ws "}"
string ::= "\"" char* "\""
char ::= [^"\\] | "\\" (["\\/bfnrt] | "u" hex hex hex hex)
hex ::= [0-9a-fA-F]
ws ::= [ \t\r\n]*'''
# Strict cover mode never asks the model for lyrics: it only generates the
# Caption, and the original lyrics are copied verbatim from the input file.
JSON_GRAMMAR_ACE_CAPTION = r'''root ::= "{" ws "\"Caption\":" ws string ws "}"
string ::= "\"" char* "\""
char ::= [^"\\] | "\\" (["\\/bfnrt] | "u" hex hex hex hex)
hex ::= [0-9a-fA-F]
ws ::= [ \t\r\n]*'''
# Backwards compatible name used by the original YuE2 node.
JSON_GRAMMAR = JSON_GRAMMAR_YUE2


def grammar_for_alias(alias: str) -> str:
    """Pick the output grammar for a model alias."""
    return JSON_GRAMMAR_ACE if alias == ACE_MODEL_ALIAS else JSON_GRAMMAR_YUE2

# Defaults shared by the LLAMA_PARAMS node and the composer node.
DEFAULT_LLAMA_PARAMS: dict = {
    "ctx_size": 8192,
    "n_threads": 0,
    "flash_attn": "auto",
    "cache_type": "q8_0",
    "parallel": 1,
    "fit_target_mib": 1536,
    "image_min_tokens": 1024,
    "image_max_tokens": 1024,
    "extra_args": [],
    "llama_kwargs": {},
}


def normalize_llama_params(params: dict | None) -> dict:
    """Fill missing keys with defaults and coerce types (used by the composer)."""
    out = dict(DEFAULT_LLAMA_PARAMS)
    if isinstance(params, dict):
        for key, value in params.items():
            if key in out and value is not None:
                out[key] = value
    for key in ("ctx_size", "n_threads", "parallel", "fit_target_mib", "image_min_tokens", "image_max_tokens"):
        out[key] = int(out[key])
    out["extra_args"] = [str(a) for a in (out["extra_args"] or [])]
    out["llama_kwargs"] = dict(out["llama_kwargs"] or {})
    return out


def _read_config(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 - malformed config is ignored with a clear error later
        return {}


def _runtime_spec() -> tuple[Path, tuple[Path, ...]]:
    # 1) User-defined llama-server.exe path (highest priority).
    custom = str(_read_config(EXE_CONFIG).get("llama_server_path", "") or "").strip()
    if custom:
        exe = Path(custom).expanduser()
        if not exe.is_absolute():
            exe = (NODE_ROOT / exe).resolve()
        if not exe.is_file():
            raise RuntimeError(f"配置的 llama_server_path 不存在或不是文件：{exe}")
        libs = tuple(Path(p).expanduser().resolve() for p in _read_config(EXE_CONFIG).get("library_dirs", []) if p)
        return exe, libs or (exe.parent,)

    # 2) qwen-h3-prompt runtime (original route).
    if not RUNTIME_CONFIG.is_file():
        raise RuntimeError(
            f"找不到 llama.cpp 运行时配置：{RUNTIME_CONFIG}。请先安装 qwen-h3-prompt 节点，"
            f"或在 {EXE_CONFIG} 里配置 llama_server_path。"
        )
    try:
        config = json.loads(RUNTIME_CONFIG.read_text(encoding="utf-8"))
        exe = (SOURCE_NODE_ROOT / config["executable"]).resolve()
        libs = tuple((SOURCE_NODE_ROOT / item).resolve() for item in config.get("library_dirs", []))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"读取 {RUNTIME_CONFIG} 失败：{exc}") from exc
    if not exe.is_file():
        raise RuntimeError(f"llama-server.exe 不存在：{exe}")
    return exe, libs or (exe.parent,)


def _extra_roots() -> list[Path]:
    """User-configured extra model directories (model_paths.json)."""
    if not PATHS_CONFIG.is_file():
        return []
    try:
        config = _read_config(PATHS_CONFIG)
        folders = config.get("model_folders", [])
    except Exception:  # noqa: BLE001
        return []
    roots = []
    for item in folders if isinstance(folders, list) else []:
        if not isinstance(item, str) or not item.strip():
            continue
        path = Path(item.strip()).expanduser()
        if path.is_dir():
            roots.append(path)
    return roots


def all_model_roots() -> list[Path]:
    roots = list(SEARCH_ROOTS)
    for extra in _extra_roots():
        if extra not in roots:
            roots.append(extra)
    return roots


def _registry_names() -> list[str]:
    """Names registered in ComfyUI's global ``LLM`` model folder registry.

    Other custom nodes (QwenImagePromptOptimizer / llama-cpp / extra_model_paths)
    add their GGUF roots to ``folder_names_and_paths['LLM']``.  Reading that
    registry means the composer dropdown sees every GGUF those nodes see,
    including ones in nested subdirectories that our old top-level ``glob``
    missed.
    """
    reg = getattr(folder_paths, "folder_names_and_paths", {})
    if "LLM" not in reg:
        return []
    try:
        return list(folder_paths.get_filename_list("LLM"))
    except Exception:  # noqa: BLE001 - registry may be half-initialized
        return []


def _is_projector(name: str) -> bool:
    return "mmproj" in Path(name).name.casefold()


def model_options(projector: bool) -> list[str]:
    """Dropdown values from ComfyUI's global LLM registry + configured folders.

    Priority: global ``LLM`` registry (same source as QwenImagePromptOptimizer)
    first, then our own ``SEARCH_ROOTS`` / ``model_paths.json`` folders so old
    configurations keep working.  Absolute paths in model_paths.json are still
    honored by ``resolve_model``.
    """
    names: list[str] = []
    for name in _registry_names():
        if name.lower().endswith(".gguf") and _is_projector(name) == projector:
            if name not in names:
                names.append(name)
    for root in all_model_roots():
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.gguf")):
            is_projector = _is_projector(path.name)
            if is_projector == projector and path.name not in names:
                names.append(path.name)
            # Nested registry-relative names may not match the basename we add
            # here; avoid duplicates by checking both forms.
            try:
                rel = str(path.resolve().relative_to(root.resolve()))
            except ValueError:
                rel = path.name
            if rel != path.name and rel not in names and _is_projector(rel) == projector:
                names.append(rel)
    if not names:
        return [DEFAULT_MMPROJ if projector else DEFAULT_LLM]
    return names


def resolve_model(name: str) -> Path:
    """Accept a registry name, bare filename, or absolute GGUF path.

    Resolution order: absolute path → global LLM registry via
    ``folder_paths.get_full_path`` → our own configured roots → direct filename.
    """
    if not name or name == NO_VISION:
        raise RuntimeError("未选择有效的 GGUF 模型")
    candidate = Path(name.strip()).expanduser()
    if candidate.is_absolute():
        if candidate.is_file() and candidate.suffix.lower() == ".gguf":
            return candidate.resolve()
        raise FileNotFoundError(f"配置的模型绝对路径不存在或不是 GGUF：{candidate}")
    # 1) ComfyUI global LLM registry. get_full_path is preferred, but some
    #    ComfyUI versions don't index nested names; walk the registered roots
    #    ourselves as a fallback so registry-relative names always resolve.
    reg = getattr(folder_paths, "folder_names_and_paths", {})
    if "LLM" in reg:
        try:
            full = folder_paths.get_full_path("LLM", name)
        except Exception:  # noqa: BLE001
            full = None
        if full:
            path = Path(full).resolve()
            if path.is_file() and path.suffix.lower() == ".gguf":
                return path
        roots, _exts = reg["LLM"]
        for root in roots:
            path = (Path(root) / name).resolve()
            if path.is_file() and path.suffix.lower() == ".gguf":
                return path
    # 2) Our own configured roots (legacy behaviour).
    for root in all_model_roots():
        path = (root / name).resolve()
        if path.is_file() and path.suffix.lower() == ".gguf":
            return path
    raise FileNotFoundError(f"在已配置的模型目录里找不到模型：{name}")


@dataclass
class LlamaServer:
    model: Path
    mmproj: Path | None
    alias: str = MODEL_ALIAS
    n_gpu_layers: int = -1
    temperature: float = 0.35
    params: dict | None = None
    ctx_size: int = 8192
    fit: bool = True
    fit_target_mib: int = 1536
    n_threads: int = 0
    flash_attn: str = "auto"
    cache_type_k: str = "q8_0"
    cache_type_v: str = "q8_0"
    parallel: int = 1
    image_min_tokens: int = 1024
    image_max_tokens: int = 1024
    # Optional callable(message) used by nodes to show progress while a model
    # is being loaded (llama-server startup / GGUF load can take minutes).
    progress: object | None = None
    # "server" = 外部 llama-server.exe；"python" = ComfyUI 进程内 llama-cpp-python；
    # "auto" = 旧行为（优先外部 llama-server，缺运行时回退内嵌）。
    backend_mode: str = "auto"

    def __post_init__(self) -> None:
        # Launch parameters are supplied by the LLAMA_PARAMS node (or defaults).
        # ``extra_args`` are appended verbatim to the llama-server command line;
        # ``llama_kwargs`` are passed to llama_cpp.Llama in python mode.
        self.alias = str(self.alias or MODEL_ALIAS)
        self.grammar = grammar_for_alias(self.alias)
        p = normalize_llama_params(self.params)
        self.params = p
        self.ctx_size = p["ctx_size"]
        self.n_threads = p["n_threads"]
        self.flash_attn = str(p["flash_attn"])
        self.cache_type_k = str(p["cache_type"])
        self.cache_type_v = str(p["cache_type"])
        self.parallel = p["parallel"]
        self.fit_target_mib = p["fit_target_mib"]
        self.fit = p["fit_target_mib"] > 0
        self.image_min_tokens = p["image_min_tokens"]
        self.image_max_tokens = p["image_max_tokens"]
        self.extra_args: list[str] = p["extra_args"]
        self.llama_kwargs: dict = p["llama_kwargs"]
        mode = str(self.backend_mode or "auto").strip().lower()
        if mode in ("python", "embedded", "in-process", "comfyui"):
            mode = "python"
        elif mode in ("server", "external"):
            mode = "server"
        else:
            mode = "auto"
        self.backend_mode = mode

        def _enable_python_backend() -> None:
            try:
                import llama_cpp  # noqa: F401
            except ImportError as exc:  # noqa: BLE001
                if mode == "python":
                    raise RuntimeError(
                        "选择了『ComfyUI 内嵌（llama-cpp-python）』，但当前 ComfyUI 的 Python 环境"
                        "没有安装 llama-cpp-python。请在 ComfyUI 的 Python 环境安装 "
                        "llama-cpp-python，或把『LLM后端』切换为『外部 llama.cpp（llama-server.exe）』。"
                    ) from exc
                raise RuntimeError(
                    "没有找到 qwen-h3-prompt 的 llama-server，且当前 Python 环境也没有 llama_cpp。"
                    "请在 ComfyUI 的 Python 环境安装 llama-cpp-python 或安装 qwen-h3-prompt 节点。"
                ) from exc
            self.executable = sys.executable
            self.library_dirs = ()
            self.mode = "python"
            self.llama = None

        if mode == "python":
            _enable_python_backend()
        else:
            try:
                self.executable, self.library_dirs = _runtime_spec()
                self.mode = "server"
            except RuntimeError as exc:
                if mode == "server":
                    raise RuntimeError(
                        "LLM后端选择了『外部 llama.cpp（llama-server.exe）』，但找不到 llama-server "
                        f"运行时：{exc}。请安装 qwen-h3-prompt 节点、在 llama_server_config.json 里"
                        "配置 llama_server_path，或把『LLM后端』切换为『ComfyUI 内嵌（llama-cpp-python）』。"
                    ) from exc
                # auto（旧行为）：Instance has llama_cpp_python in its embedded
                # Python but no qwen-h3-prompt/llama-server.exe. Fall back to an
                # in-process Llama served over a tiny stdlib HTTP shim.
                _enable_python_backend()
        self.port = self._free_port()
        self.process: subprocess.Popen | None = None
        self.log = None

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def is_running(self) -> bool:
        if self.mode == "python":
            return bool(getattr(self, "_httpd", None)) and self._server_thread.is_alive()
        return self.process is not None and self.process.poll() is None

    def _log_tail(self) -> str:
        if self.mode == "python":
            return "llama_cpp in-process backend"
        if self.log is None:
            return ""
        self.log.flush()
        self.log.seek(0)
        return self.log.read().decode("utf-8", errors="replace")[-4000:]

    def _emit_progress(self, message: str) -> None:
        callback = getattr(self, "progress", None)
        if callable(callback):
            try:
                callback(message)
            except Exception:  # noqa: BLE001 - progress logging must never break loading
                pass

    def _build_args(self) -> list[str]:
        args = [
            str(self.executable),
            "--model", str(self.model),
            "--alias", self.alias,
            "--api-key", "comfyui-local",
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "--ctx-size", str(int(self.ctx_size)),
            "--parallel", str(int(self.parallel)),
            "--n-gpu-layers", str(int(self.n_gpu_layers)),
            "--flash-attn", str(self.flash_attn),
            "--cache-type-k", str(self.cache_type_k),
            "--cache-type-v", str(self.cache_type_v),
            "--jinja",
            "--no-webui",
        ]
        if int(self.n_threads) > 0:
            args.extend(["--threads", str(int(self.n_threads))])
        if self.fit:
            args.extend(["--fit", "on", "--fit-target", str(int(self.fit_target_mib))])
        if self.mmproj is not None:
            args.extend([
                "--mmproj", str(self.mmproj),
                "--image-min-tokens", str(int(self.image_min_tokens)),
                "--image-max-tokens", str(int(self.image_max_tokens)),
            ])
        # User-supplied extra args go last so they can override earlier flags.
        args.extend(self.extra_args)
        return args

    def start(self, timeout: float = 180.0) -> None:
        if self.mode == "python":
            self._start_python()
            return
        self._emit_progress(
            f"正在启动 llama-server 并加载模型：{self.model.name}（首次加载可能需要 1~3 分钟）…"
        )
        self.log = tempfile.TemporaryFile(mode="w+b")
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join(str(p) for p in self.library_dirs) + os.pathsep + env.get("PATH", "")
        options = {}
        if os.name == "nt":
            options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.process = subprocess.Popen(
            self._build_args(),
            # qwen-h3-prompt 节点可能未安装；此时用 llama-server 所在目录作为工作目录。
            cwd=str(SOURCE_NODE_ROOT if SOURCE_NODE_ROOT.is_dir() else self.executable.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            **options,
        )
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        next_report = 5.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"llama-server 启动失败：\n{self._log_tail()}")
            try:
                self._request("GET", "/health", timeout=2.0)
                self._emit_progress(
                    f"llama-server 已就绪（模型加载完成，耗时 {time.monotonic() - started:.1f} 秒）"
                )
                return
            except (OSError, RuntimeError):
                waited = time.monotonic() - started
                if waited >= next_report:
                    self._emit_progress(
                        f"模型仍在加载中…已等待 {waited:.0f} 秒，请稍候（GGUF 正在读入显存/内存）"
                    )
                    next_report += 5.0
                time.sleep(0.25)
        raise TimeoutError(f"llama-server 在 {timeout:.0f}s 内未就绪：\n{self._log_tail()}")

    def _start_python(self, timeout: float = 180.0) -> None:
        """Load llama_cpp.Llama in-process and serve the two endpoints we use."""
        import llama_cpp
        self._emit_progress(
            f"正在以 llama_cpp 进程内模式加载模型：{self.model.name}（加载完成前请稍候）…"
        )
        from llama_cpp.llama_grammar import LlamaGrammar
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        server_holder: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code: int, obj) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                if self.path.split("?")[0] == "/health":
                    self._send(200, {"status": "ok"})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):  # noqa: N802
                if self.path.split("?")[0] != "/v1/chat/completions":
                    self._send(404, {"error": "not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    messages = payload.get("messages", [])
                    kwargs = dict(
                        temperature=float(payload.get("temperature", 0.35)),
                        top_p=float(payload.get("top_p", 0.8)),
                        top_k=int(payload.get("top_k", 20)),
                        min_p=float(payload.get("min_p", 0.0)),
                        presence_penalty=float(payload.get("presence_penalty", 0.0)),
                        repeat_penalty=float(payload.get("repeat_penalty", 1.0)),
                        max_tokens=int(payload.get("max_tokens", 2048)),
                        seed=int(payload.get("seed", 0)) % 0xFFFFFFFF,
                    )
                    # Constrain output to our JSON object.  Reasoning models
                    # would otherwise emit a "thinking process" first and run
                    # out of tokens before producing any JSON at all.
                    grammar = payload.get("grammar")
                    if grammar:
                        # This llama_cpp version expects a LlamaGrammar object,
                        # not a raw GBNF string (it reads ``grammar.grammar``).
                        kwargs["grammar"] = LlamaGrammar.from_string(grammar)
                    # A caller-supplied GBNF grammar must win over the generic
                    # json_object grammar (which llama_cpp substitutes for it).
                    if payload.get("json_mode") and not grammar:
                        kwargs["response_format"] = {"type": "json_object"}
                    result = self.server.llama.create_chat_completion(messages, **kwargs)
                    content = result["choices"][0]["message"].get("content") or ""
                    self._send(200, {
                        "choices": [{"message": {"content": content}}],
                        "usage": result.get("usage", {}),
                    })
                except Exception as exc:  # noqa: BLE001
                    self._send(500, {"error": str(exc)})

        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        kwargs = dict(
            model_path=str(self.model),
            n_ctx=int(self.ctx_size),
            n_gpu_layers=int(self.n_gpu_layers),
            verbose=False,
        )
        if int(self.n_threads) > 0:
            kwargs["n_threads"] = int(self.n_threads)
        # Python mode has no direct equivalents of --flash-attn / --cache-type-k/v;
        # use llama_kwargs in llama_server_config.json to set e.g.
        # {"flash_attn": True, "cache_type_k": "q8_0", "rope_scaling": ...}.
        kwargs.update(self.llama_kwargs)
        if self.mmproj is not None:
            kwargs["mmproj_path"] = str(self.mmproj)
        # fit/fit_target_mib are llama-server options with no direct Llama
        # equivalent; n_gpu_layers already controls VRAM split here.
        # Load the GGUF in a worker thread so the node can keep printing a
        # "still loading…" heartbeat while llama_cpp reads the huge model.
        loaded = threading.Event()
        load_error: dict = {}

        def _load_model() -> None:
            try:
                httpd.llama = llama_cpp.Llama(**kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised on main thread
                load_error["error"] = exc
            finally:
                loaded.set()

        loader = threading.Thread(target=_load_model, name="yue2-llama-loader", daemon=True)
        load_started = time.monotonic()
        loader.start()
        next_report = 5.0
        while not loaded.wait(0.5):
            waited = time.monotonic() - load_started
            if waited >= next_report:
                self._emit_progress(
                    f"模型仍在加载中…已等待 {waited:.0f} 秒，请稍候（GGUF 正在读入显存/内存）"
                )
                next_report += 5.0
        if "error" in load_error:
            raise load_error["error"]
        self._emit_progress(
            f"模型加载完成（耗时 {time.monotonic() - load_started:.1f} 秒），正在启动本地接口…"
        )
        self.llama = httpd.llama
        self._httpd = httpd
        self._server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._server_thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._request("GET", "/health", timeout=2.0)
                return
            except (OSError, RuntimeError):
                time.sleep(0.1)
        raise TimeoutError(f"llama_cpp 模型在 {timeout:.0f}s 内未就绪")

    def stop(self) -> None:
        if self.mode == "python":
            httpd = getattr(self, "_httpd", None)
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
                thread = getattr(self, "_server_thread", None)
                if thread is not None and thread.is_alive():
                    thread.join(timeout=5)
                # Explicitly free llama.cpp's native model/context.  Relying on
                # __del__ alone can leave VRAM occupied until a later GC pass.
                llama = getattr(httpd, "llama", None)
                if llama is not None and hasattr(llama, "close"):
                    try:
                        llama.close()
                    except Exception:  # noqa: BLE001 - best effort cleanup
                        pass
                httpd.llama = None
                self._httpd = None
            self.llama = None
            self._server_thread = None
            self.process = None
            return
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None

    def _request(self, method: str, path: str, payload=None, timeout: float = 900.0):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Authorization": "Bearer comfyui-local", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"llama-server HTTP {error.code}: {detail}") from error

    def chat(self, messages: list[dict], *, seed: int, max_tokens: int, temperature: float,
             top_p: float = 0.8, top_k: int = 20, min_p: float = 0.0,
             presence_penalty: float = 0.0, repeat_penalty: float = 1.0,
             grammar: str | None = None) -> tuple[str, dict]:
        payload = {
            "model": self.alias,
            "messages": messages,
            "seed": int(seed) % 0xFFFFFFFF,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": float(top_p),
            "top_k": int(top_k),
            "min_p": float(min_p),
            "presence_penalty": float(presence_penalty),
            "repeat_penalty": float(repeat_penalty),
            "chat_template_kwargs": {"enable_thinking": False, "preserve_thinking": False},
            # Force structured output so thinking/reasoning models cannot spend
            # the entire token budget on a preamble (llama-server honours both
            # fields; the python shim reads them above).
            "grammar": grammar or self.grammar,
        }
        # NOTE: do NOT send response_format=json_object here.  llama_cpp
        # overwrites the supplied GBNF grammar with its generic JSON grammar
        # whenever response_format is set, which lets the model return "{}"
        # or placeholder strings like "..." and skip both required fields.
        response = self._request("POST", "/v1/chat/completions", payload)
        content = response["choices"][0]["message"].get("content") or ""
        return content.strip(), response.get("usage", {})


class ServerManager:
    def __init__(self) -> None:
        self._server: LlamaServer | None = None
        self._key: tuple | None = None

    def acquire(self, **kwargs) -> LlamaServer:
        server = LlamaServer(**kwargs)
        key = (str(server.model), str(server.mmproj), server.ctx_size,
               server.n_gpu_layers, server.fit, server.fit_target_mib,
               server.n_threads, server.flash_attn, server.cache_type_k,
               server.cache_type_v, server.parallel, server.image_min_tokens,
               server.image_max_tokens, tuple(server.extra_args),
               tuple(sorted(server.llama_kwargs.items())),
               str(server.executable), server.mode, server.alias,
               server.backend_mode)
        with LOCK:
            if self._server is not None and self._key == key and self._server.is_running:
                return self._server
            self.release()
            try:
                server.start()
            except Exception:
                # start() may have already spawned llama-server or loaded the
                # in-process model before timing out; never orphan it.
                server.stop()
                raise
            self._server = server
            self._key = key
            return server

    def release(self) -> None:
        with LOCK:
            server = self._server
            self._server = None
            self._key = None
            if server is not None:
                server.stop()


MANAGER = ServerManager()


def release_resources() -> None:
    MANAGER.release()
    gc.collect()
    comfy.model_management.soft_empty_cache(force=True)
