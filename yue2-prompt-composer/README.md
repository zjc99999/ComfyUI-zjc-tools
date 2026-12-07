# YuE2 提示词合成器（yue2-prompt-composer）

一个 ComfyUI 自定义节点：输入一句歌曲总体思路，调用本地 GGUF 大模型（llama.cpp），按 YuE2 四种制作类型的模板生成符合格式的 **音乐描述（style，英文）** 与 **歌词（lyrics，中/英可选）**，并回传 **目标时长（秒，FLOAT）**。前两路输出可直接连到 `YuE2MusicCreate` 的同名字段；第三路 `时长` 可连到 `YuE2GenerateMusic.max_duration` / `EmptyYuE2LatentAudio.seconds`。

本项目是 [ComfyUI-zjc-tools](https://github.com/zjc99999/ComfyUI-zjc-tools) 自研工具集的一部分，作为**顶层文件夹** `yue2-prompt-composer/` 存放。

---

## 一、它能解决什么问题

YuE2 音乐生成要求 `style` 严格按「语言 → 体裁 → 编制乐器 → 人声 → 情绪 → 混音 → N BPM」的英文槽位顺序书写（12–50 词、逗号分隔），`lyrics` 要用 `[Verse]` / `[Chorus]` / `[Bridge]` 等英文 section 标签独占行、段间空行。手写既要记模板又要保证 LLM 输出稳定。本节点把这些规则固化进 system prompt 模板，用本地 LLM 一次生成并做格式校验，校验失败自动重试，避免把坏 prompt 喂给 YuE2。

四种制作类型与 Feimao 的 `YuE2MusicCreate` 一致：

| 制作类型 | 输出 | 说明 |
| --- | --- | --- |
| 文生音乐 | style + lyrics | 从一句话构思带人声原创歌 |
| 音乐翻唱 | style + lyrics | 按参考曲曲谱结构填词，section 顺序需对齐 |
| ABC曲谱 | style（歌词按需） | 已有外部 ABC 曲谱，一般只生成 style |
| 纯音乐 | style（歌词强制空） | style 自动排除人声词，节点会追加 `no vocals` |

---

## 二、安装

把本文件夹整体复制到目标 ComfyUI 实例的 `custom_nodes/yue2-prompt-composer/`，重启 ComfyUI 即可：

```
D:\Ai\00-ComfyUI-Instance\ComfyUI-video\ComfyUI\custom_nodes\yue2-prompt-composer\
D:\Ai\ComfyUI_windows_portable-old\ComfyUI\custom_nodes\yue2-prompt-composer\
```

也可 `git clone` 工具集仓库后把该子目录复制/软链接过去。无额外 Python 依赖：llama.cpp 运行时三选一（见第四节）。

---

## 三、节点参数

### 输入

| 参数 | 说明 |
| --- | --- |
| 总体思路 | 一句话描述：主题、情绪、风格、场景、演唱语言等 |
| 制作类型 | 文生音乐 / 音乐翻唱 / ABC曲谱 / 纯音乐 |
| 歌词语言 | 跟随思路（默认）/ 中文 / 英文 |
| llm_model | 本地 GGUF 下拉，来自 ComfyUI 全局 LLM 注册表（见第五节） |
| vision_model | 参考图的 mmproj；不接图选 `none` |
| 目标时长秒 | 目标秒数，20–900，默认 180 |
| seed / max_tokens / temperature / n_gpu_layers / 重试次数 | 生成控制；`n_gpu_layers=-1` 全部进显存，显存紧张可调小 |
| 上下文长度 / CPU线程数 / flash_attn / KV缓存量化 / 并行槽位 / fit显存限制MiB | **llama 启动参数**（见第四节）；常用项已做成节点输入，高级项走配置文件 |
| 参考图片（可选） | 一张图作氛围参考，需同时选 vision_model |
| 自定义LLM路径 / 自定义视觉模型路径（可选，高级） | 直接填 GGUF 绝对路径，优先于下拉 |

### 输出（三路）

| 输出 | 类型 | 用途 |
| --- | --- | --- |
| 音乐描述 | STRING | 直接连 `YuE2MusicCreate.音乐描述`（style） |
| 歌词 | STRING | 直接连 `YuE2MusicCreate.歌词`（lyrics） |
| 时长 | FLOAT | 连 `YuE2GenerateMusic.max_duration` / `EmptyYuE2LatentAudio.seconds` |

每次生成结束会**强制卸载 LLM 并清空显存**，把 12GB 显卡让给 YuE2。

---

## 四、运行时与启动参数

### 运行时（三选一，自动按优先级）

1. **自定义 llama-server.exe**：在 `llama_server_config.json` 填 `llama_server_path`（绝对路径或相对插件目录），`library_dirs` 可补 DLL 搜索目录。
   ```json
   {
     "llama_server_path": "D:\\Ai\\llama\\llama-server.exe",
     "library_dirs": []
   }
   ```
   自定义 exe 须兼容 llama.cpp server HTTP API（`/health`、`/v1/chat/completions`）。
2. **qwen-h3-prompt 节点**：同目录有该节点及其 `llama-server.exe` 时直接复用。
3. **进程内 llama_cpp**：若当前 ComfyUI Python 环境装了 `llama-cpp-python`（如 `llama_cpp_python 0.4.10+cu126`），用 `llama_cpp.Llama` 加载模型，并由轻量 stdlib HTTP shim 提供 `/health` 与 `/v1/chat/completions`。此时 `fit` 不适用，显存切分由 `n_gpu_layers` 控制。

路径无效会报错并回退下一优先级。改配置后需重启 ComfyUI。

### 启动参数（两级配置）

**第一级 — 节点输入（常用项，无需改文件）**：`n_gpu_layers`、`上下文长度`（--ctx-size）、`CPU线程数`（--threads）、`flash_attn`（--flash-attn: auto/on/off）、`KV缓存量化`（--cache-type-k/v: q8_0/f16/bf16/...）、`并行槽位`（--parallel）、`fit显存限制MiB`（--fit-target，填 0 关闭 fit）。这些直接传到 llama-server 命令行 / llama_cpp.Llama。

**第二级 — 配置文件（任意参数，优先级更高）**：`llama_server_config.json` 的两个字段：

```json
{
  "llama_server_path": "",
  "library_dirs": [],
  "extra_args": ["--rope-scaling", "linear", "--rope-scale", "2"],
  "llama_kwargs": {"flash_attn": true, "n_batch": 512}
}
```

- `extra_args`（server 模式）：数组元素**原样追加到命令行末尾**，可覆盖前面的同项；例如上面给 llama.cpp 设置 rope 缩放。
- `llama_kwargs`（python 模式）：字典直接作为 `llama_cpp.Llama(**kwargs)` 的额外关键字参数；例如 `flash_attn`、`n_batch`、`rope_scaling`、`tensor_split` 等。`model_path/n_ctx/n_gpu_layers/mmproj_path` 由节点控制，不要在这里重复填。

优先级规则：**配置文件 > 节点输入**。凡配置文件里显式写出的项，会覆盖节点界面的同项；配置里留空/默认则以节点输入为准。真正无对应节点的参数（如 rope 缩放）只能放配置文件。改完配置需重启 ComfyUI。

---

## 五、LLM 下拉来源（重点）

`llm_model` / `vision_model` 下拉**优先读取 ComfyUI 全局 LLM 模型注册表** `folder_paths.folder_names_and_paths["LLM"]` + `get_filename_list("LLM")`，与 `QwenImagePromptOptimizer`、`extra_model_paths.yaml` 共用同一注册表。凡别的提示词节点能扫到的 GGUF（含嵌套子目录），这里也能扫到；注册表为空时回退扫描 `model_paths.json` 目录与旧默认目录。

加载其它模型的三种方式：

1. 节点「自定义LLM路径」填绝对路径（最优先，无视下拉）。
2. 编辑 `model_paths.json` 的 `model_folders`（目录下 `.gguf` 进下拉）或 `model_files`（单个绝对路径）。
3. 把 GGUF 放进已注册到 ComfyUI `LLM` 类别的目录（`models/LLM/`、`extra_model_paths.yaml` 的 `LLM:` 路径等）。

视觉模型(mmproj)同理，不接参考图选 `none`。

---

## 六、模板与校验

`templates/` 下每个制作类型一个 Markdown 文件，是给 LLM 的 system prompt（含 style 槽位顺序、歌词 section 规范与 JSON 输出约定）。改风格写法改这里，不用动代码。

- **style**：英文 8–60 词、逗号分隔；纯音乐禁止人声词。
- **lyrics**：合法 section 标签独占行、段间空行；禁止把音乐说明写进歌词；纯音乐强制空。

校验失败以更高 temperature 重试；仍失败抛可读错误。**容错 JSON 解析**：uncensored / heretic 类模型偶尔输出真实换行、thinking 前言或中文引号，`extract_json` 已支持去代码围栏、剥前言、控制字符转义、字段兜底抓取。失败时错误信息带模型原始输出片段，日志打印完整原文（`[YuE2提示词] 模型原始输出`）。

---

## 七、目录结构

```
yue2-prompt-composer/
├── __init__.py               ComfyUI 节点注册入口
├── nodes.py                  节点定义（YuE2PromptComposer）
├── llama_runtime.py          llama.cpp / llama_cpp 运行时、模型注册表扫描、进程管理
├── composer.py               prompt 构造、JSON 解析、格式校验
├── README.md                 本文档
├── INSTALL.md                安装与更新说明
├── model_paths.json          额外 GGUF 目录/文件配置
├── llama_server_config.json  自定义 llama-server.exe 配置
├── .gitignore
└── templates/                四种制作类型的 system prompt
    ├── 文生音乐.md
    ├── 音乐翻唱.md
    ├── ABC曲谱.md
    └── 纯音乐.md
```
