# 安装

本目录是 ComfyUI 自定义节点 `yue2-prompt-composer` 的源码。GitHub 上作为 [ComfyUI-zjc-tools](https://github.com/zjc99999/ComfyUI-zjc-tools) 工具集的 `yue2-prompt-composer/` 子目录维护。

## 安装 / 更新

把整个目录复制（或软链接）到目标 ComfyUI 实例的 `custom_nodes/yue2-prompt-composer/`，重启 ComfyUI 即可。例如：

```
D:\Ai\00-ComfyUI-Instance\ComfyUI-video\ComfyUI\custom_nodes\yue2-prompt-composer\
D:\Ai\ComfyUI_windows_portable-old\ComfyUI\custom_nodes\yue2-prompt-composer\
```

本仓库已经同步到以上两个现有实例。更新时把仓库里改过的文件复制过去，重启 ComfyUI。

## 配置

- `model_paths.json`：登记额外的 GGUF 模型目录 / 绝对路径（可选）。
- `llama_server_config.json`：自定义 `llama-server.exe` 路径（启动参数已移到画布上的「YuE2 LLAMA参数」节点，见 README「启动参数」）。
- `templates/*.md`：YuE2 每种制作类型的 system prompt，改风格写法无需动代码。
- `templates_ace/*.md`：ACE Music V1 Flash 的 `歌曲创作` / `翻唱` / `纯音乐` 模板。改 ACE 的 Caption/Lyrics 写法改这里。

## 运行时优先级

1. `llama_server_config.json` 的 `llama_server_path`
2. 同目录 `qwen-h3-prompt` 节点的 `llama-server.exe`
3. 当前 ComfyUI Python 环境的 `llama-cpp-python`（进程内 HTTP shim）

节点每次结束都会强制卸载 LLM，释放显存给 YuE2 / ACE Music。

## 新增 ACE 节点

画布上会同时出现 **ACE 提示词合成器（Windows）** 与 **ACE LLAMA参数**，与 YuE2 两个节点并存。ACE 节点输出 `Caption` / `Lyrics` / `时长`，连到 ACE 基础生成工作流即可；模板在 `templates_ace/`，不需要额外 Python 依赖。契约与边界见 [ACE_ADAPTER.md](ACE_ADAPTER.md)。

> **平台说明**：当前 ACE 提示词合成器在节点名与描述中标记为 **Windows 专用**。它默认读取 Windows 路径的 `llama_server_config.json`、`model_paths.json` 与 `llama-server.exe`，Qwen4 Strata 后端还依赖 PowerShell；如果把节点目录直接同步到 Ubuntu 而不修改这些路径/运行时配置，会报找不到 llama-server 或模型。内部类型 ID 仍为 `AceMusicPromptComposer`，旧工作流可继续加载。

## 新增通用文本拼接节点

画布上还会出现 **带来源拼接文本**（`TextJoinWithSource`，`text` 分类）。用 `拼接数量`（1–16）控制前 N 段 `文本` 参与拼接，`来源标注` 用 `|` 分隔每段标题（默认 `歌曲风格|歌词`；也兼容旧版换行），输出按「标注换行正文、段间空行」拼好；再连 ComfyUI 内置 **Save Text** 即可存成文档。文本框默认两行高、可拖下沿拉高或缩回，减少 `拼接数量` 时节点会跟着收缩。ACE 工作流里把 `Caption` 接 `文本1`、`Lyrics` 接 `文本2` 即可。

## 新增 ACE 翻唱转谱节点

画布上还会出现 **ACE翻唱：MP3转ABC与plan**（`AceCoverAudioToScorePlan`，`audio/ace` 分类）。它用 SheetSage2 把 `LoadAudio` 读进来的 MP3/WAV 转成 ABC，并从 ABC 头生成 ACE Music Flash 翻唱需要的 YAML `plan`，直接接到 `TextEncodeAceMusicFlash` 的 `abc` / `plan`。

首次使用需下载音频编码器（约 1.39 GB，CC BY-NC 4.0，仅限非商业使用）：

```
https://huggingface.co/Comfy-Org/YuE2/resolve/main/audio_encoders/sheetsage2_bf16.safetensors
```

放到目标 ComfyUI 的 `models/audio_encoders/` 后重启 ComfyUI；节点下拉会自动列出该目录。原版内置 `SheetSage2AudioToABC` 只输出 ABC，不会生成 plan，也没有自动释放显存；本节点补上 plan 并在转录后清空显存。用法见 README 第九节。

## 新增 ACE 翻唱文件读取与路由节点

- **ACE翻唱：读取歌词TXT**（`AceCoverLoadLyricsTxt`）：从 `ComfyUI/input` 列 `.txt`/`.lrc`，节点上有 **「上传」按钮**可直接上传到 `input/ace_lyrics/` 并自动选中；输出 `参考歌词` 给提示词合成器的同名输入。
- **ACE翻唱：读取风格与歌词TXT**（`AceCoverLoadCaptionLyricsTxt`）：从 `ComfyUI/output` 与 `ComfyUI/input` 列 `.txt`/`.md`，同样有 **「上传」按钮**（上传到 `input/ace_caption_lyrics/`）。按 `【1. 歌曲风格】` / `【2. 歌词】` 标注拆成 `caption`/`lyrics`，并输出 `已有文件` 用于路由：`True` 直接用读到的文件，`False` 走提示词优化器重新生成。默认值为 `<不读取文件（走提示词优化器重新生成）>`，不会误读文件。
- **ACE翻唱：LRC转结构歌词**（`AceCoverLrcToStructuredLyrics`）：把带时间戳的 LRC 按 ABC 段落补 `[Verse]`/`[Chorus]` 标签（同名段落按出现顺序独立分组）；若没有可解析的 ABC 段落结构（无法确认原曲结构），则不猜测标签，只输出纯歌词正文。新增 `严格约束原歌词` 开关（默认 `True`），输出 `严格约束` 接到提示词合成器同名输入。

**严格模式**：`ACE 提示词合成器` 的 `严格约束原歌词` 默认 `True`。开启后，若参考歌词含完整明确的段落标签（原曲结构已确认），只把段落/句数/每句字数范围作为“结构模板”喂给模型，模型按主题思想原创新歌词，段落标签/顺序/每段句数需对齐，每句字数需落在允许范围（约 ±20%，至少 ±1 字）；若无法确认结构，则不输出任何结构标签，但仍须保持原歌词相同句数与每句字数允许范围，只给纯歌词正文。两种模式都不让模型看到原词正文，生成结果若与原词高度相似会自动判重试；未对齐句数/字数也会自动重试。关闭后模型同时生成 Caption 与歌词，原歌词正文作为参考。详见 README 第七、九节。

## 验证

改完代码或模板后，可在仓库根目录离线跑冒烟测试（无需 ComfyUI 启动）：

```powershell
python -m py_compile composer.py llama_runtime.py nodes.py __init__.py ace_cover_audio.py ace_lrc.py
python _ace_smoke_test.py
python _ace_cover_audio_test.py
python _ace_lrc_test.py
```

输出 `ACE adapter smoke test: PASS`、`ACE cover audio helper test: PASS`、`LRC structure test: PASS` 表示 ACE 节点注册、grammar、Caption/Lyrics 校验、YuE2 回归、带来源文本拼接、MP3→ABC/plan 头部解析，以及 LRC 时间轴解析/结构切分均通过。若系统 `python` 没有 numpy/Pillow，请用 ComfyUI 自带的 Python 环境跑 `_ace_smoke_test.py`。

调试日志 `ace_prompt_debug.log`、`llama_server.log` 已在 `.gitignore` 中忽略，不会提交到仓库。

## 新增 Strata 后端与 Qwen4 通用提示词优化器

- 新增文件：`strata_runtime.py`（Strata 服务管理）、`qwen4_nodes.py`（`Qwen4StrataPromptOptimizer`）。
- YuE2 / ACE 提示词合成器新增可选输入：`LLM后端`（三选一：`ComfyUI 内嵌（llama-cpp-python）` / `外部 llama.cpp（llama-server.exe）` / `Qwen4 Strata（本机便携版）`；默认按本机环境选择——有外部 llama-server 用外部，否则有 llama-cpp-python 用内嵌）、`Strata工具包目录`（默认 `D:\Ai\Qwen4-35B-GSQ-RCO-Portable`）、`Strata启动档位`（默认 `64k-df2`）、`Strata自动启动`、`Strata用后卸载`。
- 使用 Strata 前会清空 ComfyUI 已加载模型/显存，并通过便携版 `core\Launcher.ps1` 启动/加载服务（`http://127.0.0.1:8095`），用后按需 `/unload`。
- 更新时把 `strata_runtime.py`、`qwen4_nodes.py`、`nodes.py`、`__init__.py` 复制到 ComfyUI 实例并重启；`__init__.py` 已合并本扩展原有节点与 Qwen4 节点。
- 验证：离线 `python -m py_compile strata_runtime.py qwen4_nodes.py nodes.py __init__.py`；在线可在画布中试跑节点（输出接 PreviewAny / SaveText）。
