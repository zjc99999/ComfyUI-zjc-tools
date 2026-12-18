# YuE2 提示词合成器（yue2-prompt-composer）

一个 ComfyUI 自定义节点包：原有 **YuE2 提示词合成器** 输入一句歌曲思路，调用本地 GGUF 大模型（llama.cpp）生成 YuE2 的 **style（英文）** 与 **lyrics（中/英可选）**；新增 **ACE 提示词合成器** 生成 ACE Music V1 Flash 的 **Caption / Lyrics / 时长**。两者复用同一套运行时、互不覆盖，可同时放在画布上。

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
| llama参数（可选） | 连「YuE2 LLAMA参数」节点设置上下文/线程/显存等；不接则用全部默认值（见第四节） |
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

### 启动参数 —— 「YuE2 LLAMA参数」节点

llama 启动参数收敛到一个独立节点 **YuE2 LLAMA参数**（`yue2 tools` 类），其输出连到主节点 **YuE2 提示词合成器** 的 `llama参数` 输入：

- 常用项有默认值：`上下文长度`(--ctx-size, 8192)、`CPU线程数`(--threads, 0=自动)、`flash_attn`(auto/on/off)、`KV缓存量化`(--cache-type-k/v)、`并行槽位`(--parallel)、`fit显存限制MiB`(--fit-target, 0=关 fit)、`图片最小/最大token`(--image-min/max-tokens)。
- **额外参数**文本框：两种写法——
  - 每行一个参数，原样追加到 llama-server 命令行末尾（可覆盖上面的同项），例如：
    ```
    --rope-scaling linear
    --rope-scale 2
    ```
  - JSON 形式（python 模式下覆盖 `llama_cpp.Llama` 构造参数），例如：
    ```json
    {"llama_kwargs": {"flash_attn": true, "n_batch": 512}}
    ```
- `n_gpu_layers` 仍留在主节点上（按显存情况调）。**不接「llama参数」节点时，主节点用全部默认值**，行为与早期版本一致。

运行时 exe 路径配置仍在 `llama_server_config.json`（改完重启 ComfyUI）：

```json
{
  "llama_server_path": "D:\\Ai\\llama\\llama-server.exe",
  "library_dirs": []
}
```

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

**思考型模型（Qwen3.x / DeepSeek-R1 等）的兼容**：这类模型默认会先输出一大段 `Here's a thinking process:` 推理，把 `max_tokens` 绝大部分甚至全部吃光，导致根本没生成 JSON（典型报错：`模型输出不是合法 JSON`，原始输出片段全是推理文字且中途截断）。节点已从三方面根治：
1. **GBNF 语法约束**：请求里带一段 JSON grammar（`llama-server` 用 `grammar` 字段、进程内 python 模式用 `create_chat_completion(grammar=...)`），强制模型第一个 token 就是 `{`，先产出 `{"style":..., "lyrics":...}` 再无余力推理；同时带 `response_format={"type":"json_object"}`。
2. **system prompt 明确禁止推理**：要求第一个字符是 `{`、最后一个是 `}`，不许输出思考/说明文字。
3. **默认 `max_tokens` 提到 4096**（上限 16384），思考型模型更保险；旧工作流里设成 2048 也没问题，因为语法约束已保证 JSON 优先。

`llama-server` 模式与进程内 `llama_cpp` 模式（8189 这种没装 qwen-h3-prompt 的实例）都走同一套约束，行为一致。

---

## 七、ACE Music V1 Flash 适配（新增）

节点 **ACE 提示词合成器**（`AceMusicPromptComposer`）输出 `Caption` / `Lyrics` / `时长`，直接连 ACE 基础生成工作流的 Caption / Lyrics / Duration 输入（通常是节点 2/3/4）。

| 制作类型 | 说明 |
| --- | --- |
| 歌曲创作 | 自由英文 Caption + 带结构标签歌词；ACE 自己生成 plan/abc |
| 纯音乐 | Caption 只描述器乐；Lyrics 只保留结构标签（ACE 内部转成 `[Instrumental]`） |
| 翻唱 | 只生成风格与对齐原曲的歌词；abc/plan 由翻唱工作流节点 19/20 从参考音频转谱提供 |

与 YuE2 节点的关键差异：

- 输出键为 `Caption` / `Lyrics`（首字母大写），使用独立的 GBNF grammar 和 `ace-composer` 模型别名，**不会影响原 YuE2 的 `style`/`lyrics` 契约**。
- Caption：英文单行、自由描述、**必填非空**；可写 BPM / 调性 / 拍号；歌词不是英文时必须点名语言；没有 12–50 词槽位限制。
- Lyrics：`[...]` 结构标签独占行即可，接受描述性标签；空字符串表示纯音乐；`Caption + Lyrics ≤ 4096` 字符。
- 歌词语言下拉覆盖 ACE 官方 30 种语言：选择后写入 Caption 并约束 Lyrics；`跟随思路` 则由总体思路决定。
- 目标时长 10–600 秒，第三路回传 `FLOAT`，可直连 ACE 的 `Maximum duration`。
- 不输出 plan/abc：基础生成节点会自行生成；翻唱场景请用外部转谱节点。

模板在 `templates_ace/`；校验失败同样自动重试，结束后强制卸载 LLM 释放显存。可选 **ACE LLAMA参数** 节点与 YuE2 版字段完全一致。适配边界与校验规则见 [ACE_ADAPTER.md](ACE_ADAPTER.md)。

节点菜单分类：YuE2 两个节点在 `yue2 tools`，ACE 两个节点在 `ace tools`；这个分类只影响 ComfyUI 菜单/搜索的分组显示，不影响工作流按类名引用节点。

**开发验证**：仓库根目录的 `_ace_smoke_test.py` 用桩模块绕过 ComfyUI 依赖，覆盖节点注册、双 grammar 分离、语言注入、纯音乐标签过滤、4096 字符上限、旧键兼容以及 YuE2 回归。执行：

```powershell
python -m py_compile composer.py llama_runtime.py nodes.py __init__.py
python _ace_smoke_test.py
```

输出 `ACE adapter smoke test: PASS` 即表示通过与原 YuE2 节点的兼容性检查。

---

## 八、带来源拼接文本节点（通用）

ComfyUI 内置只有 **Concatenate Text**（两段 + 分隔符）和 **Save Text**（写文件），没有「按数量拼接多段并自动标注来源」的节点。本插件新增 **带来源拼接文本**（`TextJoinWithSource`），放在 `text` 分类：

- `拼接数量`：1–16，只取前 N 个 `文本` 输入，后面的忽略。
- `来源标注`：多行，每行一个来源名，依次对应 `文本1`、`文本2`……；空行或行数不足时自动填 `来源 N`。
- `文本1`…`文本16`：可连线的字符串输入（多行）。
- `段落间空行`（默认开）：段间 `\\n\\n`，关闭则 `\\n`。
- `包含序号`（默认关）：在标注前加 `1. ` 这样的序号。

节点界面只显示前 `拼接数量` 个文本框；改数量时会自动隐藏多余输入框，但它们的连线/值仍保留，方便临时切换段数。

输出格式（默认）：

```
【歌曲风格】
<文本1>

【歌词】
<文本2>
```

ACE 工作流用法：`AceMusicPromptComposer.Caption` → `文本1`，`Lyrics` → `文本2`，`拼接数量=2`，`来源标注` 填 `歌曲风格` 换行 `歌词`；输出连到内置 **Save Text** 节点即可保存为 `.txt` / `.md`。冒烟测试已覆盖该输出格式。

---

## 九、目录结构

```
yue2-prompt-composer/
├── __init__.py               ComfyUI 节点注册入口
├── nodes.py                  节点定义（YuE2 两个 + ACE 两个 + 文本拼接一个）
├── web/text_join.js          前端扩展：按拼接数量隐藏多余文本框
├── llama_runtime.py          llama.cpp / llama_cpp 运行时、双 grammar、模型注册表扫描、进程管理
├── composer.py               prompt 构造、JSON 解析、YuE2/ACE 双格式校验
├── README.md                 本文档
├── INSTALL.md                安装与更新说明
├── ACE_ADAPTER.md            ACE 适配契约、边界与验证说明
├── _ace_smoke_test.py        ACE 适配冒烟测试（离线，不需要 ComfyUI）
├── model_paths.json          额外 GGUF 目录/文件配置
├── llama_server_config.json  自定义 llama-server.exe 路径配置
├── .gitignore
├── templates/                YuE2 四种制作类型的 system prompt
│   ├── 文生音乐.md
│   ├── 音乐翻唱.md
│   ├── ABC曲谱.md
│   └── 纯音乐.md
└── templates_ace/            ACE 三种制作类型的 system prompt
    ├── 歌曲创作.md
    ├── 翻唱.md
    └── 纯音乐.md
```
