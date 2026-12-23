# YuE2 提示词合成器（yue2-prompt-composer）

一个 ComfyUI 自定义节点包：原有 **YuE2 提示词合成器** 输入一句歌曲思路，调用本地 GGUF 大模型（llama.cpp）生成 YuE2 的 **style（英文）** 与 **lyrics（中/英可选）**；由其拷贝出的 **YuE2 提示词合成器（Ubuntu）** 与 **YuE2 提示词合成器（Windows）** 保持业务提示词、输出键（`音乐描述`/`歌词`/`时长`）与校验规则完全不变，仅把「LLM 引擎及模型选择」分别对齐 **ACE 提示词合成器（Ubuntu）** 与 **ACE 提示词合成器（Windows）**（见第十三节）；**ACE 提示词合成器（Windows）** 生成 ACE Music V1 Flash 的 **Caption / Lyrics / 时长**；同时注册 **ACE 提示词合成器（Ubuntu）**（Ubuntu 本机版，所有平台均注册；Linux 原生适用，Windows 下可使用内嵌后端或配置 LMR 目录后使用 LMR 后端），复用同一套提示词/校验逻辑，但引擎改走本机可用的三种后端；**ACE翻唱：MP3转ABC与plan** 用 SheetSage2 把参考歌曲转成 ACE 翻唱所需的 `abc` 与 `plan`。这些节点复用同一套运行时、互不覆盖，可同时放在画布上。

> **平台标识**：**ACE 提示词合成器（Windows）** 与 **YuE2 提示词合成器（Windows）**（节点显示名原样）依赖 Windows 下的 `llama-server.exe`、`llama_server_config.json` 中的 Windows 路径、`model_paths.json` 中的 Windows 模型目录，以及 Qwen4 Strata 便携版的 PowerShell 启动器；**Ubuntu / Linux 下请使用 `ACE 提示词合成器（Ubuntu）`**（内部节点类型 ID `AceMusicPromptComposerUbuntu`）与 **`YuE2 提示词合成器（Ubuntu）`**（内部节点类型 ID `YuE2PromptComposerUbuntu`），它们不会注册 Windows 节点所依赖的 PowerShell/Portable 路径。这些 Ubuntu 节点现在会在 **Windows 与 Linux 上均注册**；Linux 原生使用三种本机后端，Windows 下可直接使用 `ComfyUI 内嵌（llama-cpp-python）` 后端（LMR 两个后端需把 `LMR项目目录` 指向本机 local-models-router 目录）。原有 Windows 节点行为不变。`llama_server_config.json` 与 `model_paths.json` 是**按机器/平台各自维护的本地配置**：Windows 保留 `D:\Ai\llamacpp\llama-server.exe` 等路径，Ubuntu 把 `llama_server_path` 留空（走内嵌或本机 LMR 后端）。已保存工作流不受节点显示名影响。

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
# Windows
D:\Ai\00-ComfyUI-Instance\ComfyUI-video\ComfyUI\custom_nodes\yue2-prompt-composer\
D:\Ai\ComfyUI_windows_portable-old\ComfyUI\custom_nodes\yue2-prompt-composer\

# Ubuntu / Linux
/home/zhan/ComfyUI-Scenes/via/custom_nodes/yue2-prompt-composer/
```

也可 `git clone` 工具集仓库后把该子目录复制/软链接过去。无额外 Python 依赖：llama.cpp 运行时三选一（见第四节）；Ubuntu 下还有本机 LMR 后端可选（见第十二节、第十三节）。

**四处同步位置**（代码/文档保持一致，本机配置各自维护）：

1. GitHub 主仓库：[ComfyUI-zjc-tools](https://github.com/zjc99999/ComfyUI-zjc-tools) 的 `yue2-prompt-composer/` 子目录（`main` 分支）
2. 项目源码目录：`/run/media/zhan/d/Projects/dsh/yue2/yue2-prompt-composer/`
3. Windows ComfyUI-video 实例：`/run/media/zhan/d/Ai/00-ComfyUI-Instance/ComfyUI-video/ComfyUI/custom_nodes/yue2-prompt-composer/`
4. Ubuntu ComfyUI-via 实例：`/home/zhan/ComfyUI-Scenes/via/custom_nodes/yue2-prompt-composer/`

> **本机配置不要跨机覆盖**：`llama_server_config.json` / `model_paths.json` 是每台机器各自的配置。Windows 用 `D:\Ai\llamacpp\llama-server.exe` 等路径；Ubuntu 下把 `llama_server_path` 留空、`library_dirs` 置空数组（Ubuntu 版节点走内嵌或 LMR，不读这些路径）。同步代码时**不要**把 Windows 配置覆盖到 Ubuntu 实例，反之亦然。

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
1. **GBNF 语法约束**：请求里带一段 JSON grammar（`llama-server` 用 `grammar` 字段、进程内 python 模式用 `create_chat_completion(grammar=...)`），强制模型第一个 token 就是 `{`，先产出 `{"style":..., "lyrics":...}` 再无余力推理。
2. **system prompt 明确禁止推理**：要求第一个字符是 `{`、最后一个是 `}`，不许输出思考/说明文字。
3. **默认 `max_tokens` 提到 4096**（上限 16384），思考型模型更保险；旧工作流里设成 2048 也没问题，因为语法约束已保证 JSON 优先。

**不要混用 `response_format`**：进程内 `llama_cpp` 一旦收到 `response_format={"type":"json_object"}`，会用通用 JSON grammar 覆盖我们传入的 GBNF，导致模型漏字段或输出 `...` 占位符（典型报错：`Caption/Lyrics 不能只写省略号/占位符`）。因此 `chat()` 不再发送 `response_format`；HTTP shim 里也只在**没有**自定义 grammar 时才补这个字段。进程内模式还会把 GBNF 字符串先包成 `LlamaGrammar.from_string(...)`，否则该版本 llama_cpp 会报 `'str' object has no attribute 'grammar'`。

`llama-server` 模式与进程内 `llama_cpp` 模式（8189 这种没装 qwen-h3-prompt 的实例）都走同一套约束，行为一致。

---

## 七、ACE Music V1 Flash 适配（新增）

节点 **ACE 提示词合成器**（`AceMusicPromptComposer`）输出 `Caption` / `Lyrics` / `时长`，直接连 ACE 基础生成工作流的 Caption / Lyrics / Duration 输入（通常是节点 2/3/4）。

| 制作类型 | 说明 |
| --- | --- |
| 歌曲创作 | 生成英文 Caption + 带 ACE 结构标签歌词；参考歌词可确认结构时按参考结构（标签/顺序/句数/每句字数范围）对齐，无结构时把参考歌词仅作主题/情绪参考并按 ACE 模板自拟标签化结构；plan/abc 由 ACE 自己生成 |
| 纯音乐 | 不生成歌词，只按主题思想生成英文器乐 Caption（禁止人声/演唱/歌词描述）；Lyrics 固定返回空字符串（ACE 内部转成 `[Instrumental]`） |
| 翻唱 | 生成风格与歌词；参考歌词可确认结构时按参考结构输出标签化歌词，无结构时输出无标签纯歌词（不输出 `[Verse]`/`[Chorus]` 等标签）；abc/plan 由「ACE翻唱：MP3转ABC与plan」从参考音频转谱提供（见第九节） |

与 YuE2 节点的关键差异：

- 输出键为 `Caption` / `Lyrics`（首字母大写），使用独立的 GBNF grammar 和 `ace-composer` 模型别名，**不会影响原 YuE2 的 `style`/`lyrics` 契约**。
- Caption：英文单行、自由描述、**必填非空**；可写 BPM / 调性 / 拍号；歌词不是英文时必须点名语言；没有 12–50 词槽位限制。
- Lyrics：非纯音乐时 `[...]` 结构标签独占行即可，接受描述性标签；纯音乐固定为空字符串；`Caption + Lyrics ≤ 4096` 字符。
- 歌词语言下拉覆盖 ACE 官方 30 种语言：选择后写入 Caption 并约束 Lyrics；`跟随思路` 则由总体思路决定。
- 目标时长 10–600 秒，第三路回传 `FLOAT`，可直连 ACE 的 `Maximum duration`。
- 不输出 plan/abc：基础生成节点会自行生成；翻唱场景请用第九节的转谱节点。

模板在 `templates_ace/`；校验失败同样自动重试，结束后强制卸载 LLM 释放显存。可选 **ACE LLAMA参数** 节点与 YuE2 版字段完全一致。适配边界与校验规则见 [ACE_ADAPTER.md](ACE_ADAPTER.md)。

**歌词结构、严格 / 宽松模式**（`AceMusicPromptComposer` 三模式规则，与 Ubuntu 版一致）：

- `参考歌词`：可接 `ACE翻唱：读取歌词TXT` / `ACE翻唱：读取风格与歌词TXT` / `ACE翻唱：LRC转结构歌词` 的输出；纯音乐模式忽略参考歌词。
- 参考歌词是否带 ACE 可识别结构标签（`[Intro]`/`[Verse]`/`[Chorus]` 等）**只由参考歌词本身决定**，不受 `严格约束原歌词` 开关影响。
  - 结构已确认：歌曲创作与翻唱都按该结构的段落标签/顺序/段落数/每段句数/每句字数范围对齐写新词；不把原词正文发给模型（只给结构模板）；重试耗尽仍保留带标签歌词并记录警告。
  - 翻唱且结构未确认：只输出无标签纯歌词正文；严格模式下仍对齐原歌词句数与每句字数范围，宽松模式允许自由改写段落/句式/字数。
  - 歌曲创作且结构未确认（含无参考歌词）：按 ACE 模板自拟标签化结构，必须输出带 `[Verse]`/`[Chorus]` 等正确标签的完整歌词，不得输出无标签纯歌词；不强制对齐原歌词句数/字数。
- `严格约束原歌词`（BOOLEAN，默认 `True`）：开启时检测照抄（三字片段重合≥35% 或最长相同片段≥16 字判照抄并重试），对「翻唱+结构未确认」强制句数/每句字数对齐；关闭时参考歌词正文可作为主题/情绪参考发给模型，不强制字数/断句/段落对齐，但仍禁止照抄。

节点菜单分类：YuE2 两个节点在 `yue2 tools`，ACE 两个节点在 `ace tools`；这个分类只影响 ComfyUI 菜单/搜索的分组显示，不影响工作流按类名引用节点。

**开发验证**：仓库根目录的 `_ace_smoke_test.py` 用桩模块绕过 ComfyUI 依赖，覆盖节点注册、双 grammar 分离、语言注入、纯音乐标签过滤、4096 字符上限、旧键兼容以及 YuE2 回归。执行：

```powershell
python -m py_compile composer.py llama_runtime.py nodes.py __init__.py ace_cover_audio.py ace_lrc.py
python _ace_smoke_test.py
python _ace_cover_audio_test.py
python _ace_lrc_test.py
```

输出 `ACE adapter smoke test: PASS`、`ACE cover audio helper test: PASS`、`LRC structure test: PASS` 即表示 ACE 适配、ABC/plan 与 LRC 结构切分均通过。

---

## 八、带来源拼接文本节点（通用）

ComfyUI 内置只有 **Concatenate Text**（两段 + 分隔符）和 **Save Text**（写文件），没有「按数量拼接多段并自动标注来源」的节点。本插件新增 **带来源拼接文本**（`TextJoinWithSource`），放在 `text` 分类：

- `拼接数量`：1–16，只取前 N 个 `文本` 输入，后面的忽略。
- `来源标注`：单行输入，用 `|` 分隔多个来源名（也兼容旧版的换行、`;`、`；`、`、`），依次对应 `文本1`、`文本2`……；某项为空或数量不足时自动填 `来源 N`。默认值 `歌曲风格|歌词` 就是给第一段标「歌曲风格」、第二段标「歌词」。
- `文本1`…`文本16`：可连线的字符串输入（多行）。这些文本框默认压到两行高度，鼠标拖文本框下沿可拉高/缩回；改 `拼接数量` 时节点高度会跟着收缩。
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

ACE 工作流用法：`AceMusicPromptComposer.Caption` → `文本1`，`Lyrics` → `文本2`，`拼接数量=2`，`来源标注` 填 `歌曲风格|歌词`；输出连到内置 **Save Text** 节点即可保存为 `.txt` / `.md`。冒烟测试已覆盖该输出格式。

---

## 九、ACE 翻唱：MP3 转 ABC 与 plan（新增）

ComfyUI 内置 **SheetSage2AudioToABC** 只能把音频转成 ABC，没有音频直接生成翻唱 plan 的节点；翻唱工作流节点 19/20 原来要手工粘贴 abc/plan。新增 **ACE翻唱：MP3转ABC与plan**（`AceCoverAudioToScorePlan`）一次完成两步，输出直接对接 **TextEncodeAceMusicFlash** 的 `abc` / `plan` 输入。

### 使用前准备

1. 下载 SheetSage2 音频编码器（约 1.39 GB）：
   `https://huggingface.co/Comfy-Org/YuE2/resolve/main/audio_encoders/sheetsage2_bf16.safetensors`
2. 放到 `ComfyUI/models/audio_encoders/`（没有就新建），重启 ComfyUI。许可为 CC BY-NC 4.0，仅限非商业使用。
3. 节点里 `音频编码器` 下拉会自动列出该目录中的文件；选到非 SheetSage2 编码器会直接报错，不会误用 MERT。

### 输入 / 输出

- `audio`：接 **LoadAudio** 的 AUDIO 输出，MP3/WAV 均可（LoadAudio 会解码为 32-bit float）。
- `音频编码器`：选 `sheetsage2_bf16.safetensors`。
- `caption`：符合官方 ACE Caption 模板的**纯风格/声音描述**。填写后，节点会把你输入的风格描述与转谱自动生成的原曲要素拼接，输出形如 `<你的caption>, A♭ major song at 62 BPM in 4/4 time, following the transcribed melody and chords, Chinese-language vocals, 205.4 seconds long`，不会丢失调性/速度/拍号/转谱方式/时长/语言；留空时自动生成 `cover of a ...` 兜底英文描述。本节点的 `caption` 输出和 `plan` 中的 caption 都不附加任何给 LLM 的中文说明——官方 `TextEncodeAceMusicFlash` 会把 plan 的 caption 同时嵌入音乐 token 和 caption 提示，混入说明文字会造成底噪/生成异常。
- `language`（可选）：原歌词语言代码（官方取值如 `zh` / `yue` / `en` / `ja` / `ko`），填写后会写进 plan 的 `language` 字段，并在自动兜底 caption 中带上语言；官方编码器对非空歌词若未指定 language 会默认按 `en` 处理，中文歌建议填 `zh`（粤语 `yue`）。留空则不写该字段。
- `mode`：`full` = 旋律+和弦（更贴近原曲）；`melody` = 仅旋律（伴奏自由度更高，对应 ComfyUI 内置节点的 `melody`）。
- 输出：`abc`、`plan`、`duration`、`bpm`、`keyscale`、`timesignature`、`caption`、`structure_hint`。其中 `bpm/keyscale/timesignature` 从 ABC 头自动解析；`caption` 是纯风格描述；`structure_hint` 是从 ABC 提取的中文结构提示（如 `原曲结构（由ABC提取）：intro 2小节 / verse 4小节 / chorus 4小节`），只给 LRC 结构切分等本地节点使用，不进入 ACE 条件。

### 工作流接法

```
LoadAudio ──AUDIO──> AceCoverAudioToScorePlan
                         ├── abc ──> TextEncodeAceMusicFlash.abc
                         ├── plan ──> TextEncodeAceMusicFlash.plan
                         ├── caption ──> TextEncodeAceMusicFlash.caption（也可接提示词合成器.思路）
                         ├── structure_hint ──> LRC转结构歌词.原曲结构
                         └── duration ──> 目标时长
```

`plan` 是 ACE 期望的 YAML 映射，形如：

```yaml
caption: "cover of a A♭ major song at 62 BPM in 4/4 time, following the transcribed melody and chords, 15.0 seconds long"
bpm: 62
keyscale: A♭ major
timesignature: 4
duration: 205.42
language: "zh"
```

### 输出项怎么接（逐项说明）

节点共有 8 个输出；`ACE Music Flash Generate Music`（`TextEncodeAceMusicFlash`）的实际输入名是 `caption`、`lyrics`、`duration`、`plan_mode`、`plan`、`abc`、`use_abc`。

| 本节点输出 | 含义 | 建议接法 |
| --- | --- | --- |
| `abc` | SheetSage2 转出的 ABC 乐谱，两声部 + 和弦 + 段落标记 | → `TextEncodeAceMusicFlash.abc`；`use_abc`（generate missing ABC）保持 `false` |
| `plan` | 从 ABC 头生成的 YAML：caption/bpm/keyscale/timesignature/duration，可选 language | → `TextEncodeAceMusicFlash` 的 `plan` 输入；先把 `plan_mode` 切到 **`use supplied plan`**，`plan` 输入框才会出现 |
| `duration` | 音频实际秒数（采样数 ÷ 采样率） | → `TextEncodeAceMusicFlash.duration`，同时 → `Empty ACE Music Flash Latent Audio.seconds` |
| `bpm` | 从 `Q:1/4=62` 解析出的速度 | 已写进 `plan`。当前 ACE 节点没有独立的 bpm 输入，这一路仅用于核对/保存文本 |
| `keyscale` | 从 `K:Ab` 解析出的调性，如 `A♭ major` | 已写进 `plan`，同上仅用于核对/保存 |
| `timesignature` | 从 `M:4/4` 解析出的分子，如 `4` | 已写进 `plan`，同上仅用于核对/保存 |
| `caption` | 符合官方模板的纯风格/声音描述；用户输入会与转谱要素（调性/BPM/拍号/转谱方式/语言/时长）拼接 | → `TextEncodeAceMusicFlash.caption`，或 → `ACE 提示词合成器.思路` |
| `structure_hint` | 从 ABC 提取的中文结构提示 `原曲结构（由ABC提取）：…小节`；有 `% @time:` 时附真实时间轴；无 `@time`（官方 ComfyUI 0.49.x 核心默认不输出）时按小节数+BPM/拍号估算，想要精确时间见下文「ABC 时间轴 @time 说明」 | → `AceCoverLrcToStructuredLyrics.原曲结构`；不接 ACE 的 caption/plan |

> `plan_mode=generate` 时 ACE 会自己生成 plan，此时你接进去的 `plan` 会被忽略；翻唱务必选 `use supplied plan`。
> `bpm/keyscale/timesignature` 输出的是**解析结果**，方便核对转谱是否正确，并不是必须连的线。

### ABC 时间轴 `% @time:` 说明（官方核心 vs 本地补丁）

- **官方 ComfyUI 默认不输出 `% @time:`**：0.49.x / 上游 master（提交 `dd235f0`，2026-12-22）的 `comfy/audio_encoders/sheetsage2_abc.py` 中，`score_to_abc()` 只写 `% label` 段落注释，不写时间。
- **Ubuntu 上 ABC 带 `% @time: 开始-结束` 是本地核心补丁**：Ubuntu 的 `sheetsage2_abc.py` 在官方版基础上额外做了：`MeasureGroup.structure_event_indices` 记录结构事件下标；`_measure_groups()` 排序并记录事件；`_structure_sections()` 计算每个段落的 subbeat 时间范围；`score_to_abc()` 在每行 `% label` 后输出 `% @time: {start:.3f}-{end:.3f}`。这不是官方版本更新。
- **没有补丁时的行为**：本节点照常输出 `structure_hint`，会按 ABC 的段落小节数、BPM、拍号估算时间轴（结果可能有几秒偏差；例如同一首测试曲，估算 intro 为 `0.000-20.241s`，打补丁后的精确值是 `0.010-20.800s`）。
- **要把 Windows 也变成精确时间**：备份目标 ComfyUI 的 `comfy/audio_encoders/sheetsage2_abc.py`（例如另存为 `sheetsage2_abc.py.bak-20261222`），用 Ubuntu 版/已打补丁的同名文件覆盖，重启 ComfyUI。当前 Windows 实例（`D:\Ai\00-ComfyUI-Instance\ComfyUI-video\ComfyUI`）已按此处理并验证：ABC 输出 `% @time: 0.010-20.800` 等，`structure_hint` 使用精确时间轴；备份位于 `comfy/audio_encoders/sheetsage2_abc.py.bak-20261222`。其它 ComfyUI 实例各自打同样的补丁。
- **验证**：跑一次 **ACE翻唱：MP3转ABC与plan**，查看 `abc` 输出是否含 `% @time:`，或确认 `structure_hint` 是否出现了真实时间轴；也可在核心目录执行 `grep -n "@time" comfy/audio_encoders/sheetsage2_abc.py`。
- **升级/恢复**：升级 ComfyUI 通常会用官方文件覆盖该核心补丁，升级后需要重新应用；若想恢复官方默认行为，把备份文件覆盖回 `comfy/audio_encoders/sheetsage2_abc.py` 并重启 ComfyUI（节点会退回估算时间轴）。

### 歌词要不要和原曲一致？能不能让大模型生成？

**要，但“一致”指的是结构一致，不一定是字面一致。** ACE 的 `lyrics` 输入会把歌词按 `[Verse]` / `[Chorus]` 等结构标签对齐到 ABC 的段落上；如果段落数、每段行数、每句音节数与原曲差太多，就会“唱不下”或串行。

- **让大模型生成**：可以。用现有的 **ACE 提示词合成器**（`AceMusicPromptComposer`），制作类型选 `翻唱`，把本节点的 `caption` 输出接到它的 `思路`；其中 `structure_hint` 输出是硬约束（`原曲结构（由ABC提取）`），可接到 `LRC转结构歌词.原曲结构` 或用于约束歌词保持相同的段落顺序、每段行数与音节数。再把它的 `Lyrics` → `TextEncodeAceMusicFlash.lyrics`，`Caption` → `TextEncodeAceMusicFlash.caption`（合成器输出的 Caption 不含结构提示，可直接用；单独跑翻唱工作流时可直接把风格输入节点或本节点 `caption` 接到 ACE 的 `caption`，不要再把中文结构提示混进 caption）。
- **想要和原歌词一样的段落结构（但换个词）**：保持 **ACE 提示词合成器** 的 `严格约束原歌词` 开启（默认 `True`），并给 `参考歌词` 接带完整段落标签的结构歌词（如 `LRC转结构歌词` 的输出）。严格模式只把原词已确认的段落/句数/每句字数范围作为模板发给模型，模型按 `主题思想` 原创新词；生成后若段落/句数/字数超出允许范围会重试，若与原词高度相似（三字片段重合≥35% 或最长相同片段≥16 字）也会判“照抄”并重试。无法确认原曲结构时不会瞎编结构标签，但仍会按原歌词句数与每句字数允许范围对齐纯歌词（句数/字数不符会重试）。
- **想要原曲原词（逐字不改）**：关闭 `严格约束原歌词`（宽松模式）也不是逐字保留——当前版本不再提供“逐字复制原词”的模式，翻唱会按主题二创新歌词。若确需原词，请直接用歌词文本节点接到 ACE 编码节点的 `lyrics`，不走提示词合成器。
- **只有听歌软件下载的 LRC（只有时间轴，没有 `[Verse]` 标签）**：用新增节点 **ACE翻唱：LRC转结构歌词**（`AceCoverLrcToStructuredLyrics`）。它利用 ABC 转谱给出的段落/小节数和 BPM，按时间戳把每句歌词归到对应段落，自动补上 `[Verse]` / `[Chorus]` 等标签，输出可直接接到提示词合成器的 `参考歌词`。`读取歌词TXT` 节点同时支持 `.txt` 和 `.lrc`（含 GBK 编码），并会自动过滤 LRC 里的作词/作曲/发行/版权声明等占位行。
  - 接法：`读取歌词TXT` 打开 `保留时间戳` → `LRC转结构歌词.lrc歌词`；`MP3转ABC与plan` 的 `structure_hint` → `原曲结构`，`bpm` → `bpm`，`timesignature` → `拍号`，`duration` → `音频时长秒`；`结构歌词` → `ACE提示词合成器.参考歌词`。
  - 原理：`bpm=60`、4/4 时每小节 4 秒；若结构是 `intro 2小节 / verse 4小节 / chorus 4小节`，则 0–8s 为 Intro、8–24s 为 Verse、24–40s 为 Chorus，LRC 第 8 秒那句就落进 Verse；同名段落按出现顺序分别归属，不会合并。没有可解析的 ABC 结构（无法确认原曲结构）时，节点不猜测标签，只输出纯歌词正文（每句一行）。
  - 注意：LRC 中的 `前奏/间奏/尾奏/纯音乐` 占位行会被自动忽略；若一首歌有多段同名 Verse，节点按 ABC 的段落顺序依次分配，不会合并。
- **两者都不做、只靠模型自由写**：模型会自己编一整首，段落数和每句字数容易和原曲对不上，正是之前“唱不下/对不上”的原因；翻唱请务必接 `思路`（结构）和/或 `参考歌词`（字数断句）。

简言之：**结构对齐交给 ABC 转谱和历史歌词的格式模板，新词内容交给模型按主题原创（严格模式不提供原词正文）**。你现在的 15 秒片段若只是测试，直接用「本节点 caption → 翻唱提示词合成器 → Lyrics」就能跑通。

内置转录模型用完立即释放并清空显存，避免长工作流爆显存。`abc`/`plan` 为纯文本，可直接保存或继续编辑。

### 文件读取、上传与路由（避免重复生成风格/歌词）

翻唱工作流常需要「已经有生成好的风格和歌词文件时，跳过提示词优化器」。新增两个读取节点与一个路由：

- **ACE翻唱：读取歌词TXT**（`AceCoverLoadLyricsTxt`）：`歌词文件` 下拉列出 `ComfyUI/input` 下的 `.txt`/`.lrc`，节点上有 **「上传」按钮**可直接上传歌词文件到 `input/ace_lyrics/` 并自动选中；`保留时间戳` 默认关闭（自动去 LRC 时间戳）。输出 `参考歌词`。
- **ACE翻唱：读取风格与歌词TXT**（`AceCoverLoadCaptionLyricsTxt`）：`文件` 下拉列出 `ComfyUI/output` 与 `ComfyUI/input` 下的 `.txt`/`.md`，同样有 **「上传」按钮**，上传到 `input/ace_caption_lyrics/` 并自动选中。按 `【1. 歌曲风格】` / `【2. 歌词】` 标注自动拆成 `caption` + `lyrics`；也接受英文 `Caption` / `Lyrics` 标注或纯歌词文本。额外输出 `已有文件`（BOOLEAN）与 `文本`，用于路由判断。
- 路由接法：该节点的 `已有文件` → `easy ifElse`（或任意条件节点）的 `boolean` 输入；`True` 分支直接用读到的 `caption`/`lyrics` 进 **带来源拼接文本** → 保存 `.txt`；`False` 分支走提示词优化器重新生成。`文件` 的默认值是 `<不读取文件（走提示词优化器重新生成）>`，此时 `已有文件=False`，不会误读到某个文件。
- **ACE翻唱：LRC转结构歌词**（`AceCoverLrcToStructuredLyrics`）新增 `严格约束原歌词` 开关（默认 `True`），输出 `严格约束`，接到 **ACE 提示词合成器** 的同名输入即可整条链路统一严格/宽松。

### 验证

```powershell
python -m py_compile ace_cover_audio.py ace_lrc.py nodes.py composer.py llama_runtime.py
python _ace_cover_audio_test.py
python _ace_lrc_test.py
python _ace_smoke_test.py
```

三项测试都输出 `PASS` 即表示 ABC 头解析、plan 拼装、LRC 结构切分和节点注册均正常。

---

## 十、目录结构

```
yue2-prompt-composer/
├── __init__.py               ComfyUI 节点注册入口
├── nodes.py                  节点定义（YuE2 两个 + ACE 两个 + 文本拼接 + ACE翻唱转谱 + 两个文件读取 + LRC转结构歌词）
├── ace_ubuntu_nodes.py       Ubuntu/Linux 本机版 ACE 节点（跨平台注册，三种本机后端）
├── web/text_join.js          前端扩展：按拼接数量隐藏多余文本框
├── web/ace_cover_lyrics_upload.js  前端扩展：两个读取节点的「上传」按钮
├── llama_runtime.py          llama.cpp / llama_cpp 运行时、双 grammar、模型注册表扫描、进程管理
├── qwen4_nodes.py            Qwen4 Strata 提示词优化器节点（Qwen4StrataPromptOptimizer）
├── strata_runtime.py         Strata 服务生命周期管理与 JSON Schema 调用
├── composer.py               prompt 构造、JSON 解析、YuE2/ACE 双格式校验
├── ace_cover_audio.py        MP3→ABC 的头部解析与 ACE plan(YAML) 拼装纯函数
├── ace_lrc.py                LRC 时间轴解析、按 ABC 结构补 [Verse]/[Chorus] 标签
├── README.md                 本文档
├── INSTALL.md                安装与更新说明
├── ACE_ADAPTER.md            ACE 适配契约、边界与验证说明
├── _ace_smoke_test.py        ACE 适配冒烟测试（离线，不需要 ComfyUI）
├── _ace_cover_audio_test.py  ABC 头解析与 plan 拼装单元测试（离线）
├── _ace_lrc_test.py          LRC 解析、ABC 结构切分与无结构回退测试（离线）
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

## 十一、Strata 后端与 Qwen4 通用提示词优化器（新增）

本扩展现在支持把大语言模型推理交给 **Strata 便携服务**（支持新版 `Qwen4-Universal-Portable`：默认目录 `D:\Ai\Qwen4-Universal-Portable`，模型来自 `config\models.json`，档位来自各模型 tiers，节点默认档位 `64k-df2`），并新增通用节点 **Qwen4 Strata 提示词优化器（通用）**（`Qwen4StrataPromptOptimizer`，分类 `qwen4 tools`）。

### 1. YuE2 / ACE 节点新增可选输入
- `LLM后端`（三选一）：
  - `ComfyUI 内嵌（llama-cpp-python）`：在 ComfyUI 进程内加载 GGUF（需当前 Python 环境已安装 llama-cpp-python），不依赖外部 llama-server.exe。
  - `外部 llama.cpp（llama-server.exe）`（找到外部 llama-server 时的默认）：启动独立 llama-server 进程，路径按 `llama_server_config.json` 里自定义路径 → 同目录 qwen-h3-prompt 的 llama-server 的顺序查找。
  - 默认值按本机环境自动选择：找到外部 llama-server 则为『外部 llama.cpp』，否则若已安装 llama-cpp-python 则为『ComfyUI 内嵌』；两者都没有时保持外部选项并在运行时给出清晰报错。
  - `Qwen4 Strata（本机便携版）`：改用本机 Qwen4 便携版服务（按需自动启动、用后卸载）；此时忽略 llm_model/vision_model/llama参数。
  - 兼容旧工作流：旧值 `llama.cpp（原）` 按“自动”处理（优先外部 llama-server，缺运行时回退内嵌）。
- 选择 Strata 时额外使用：
  - `Strata工具包目录`：便携版根目录（含 `core\Launcher.ps1`、`config\models.json`），留空用默认目录。旧工作流保存的旧目录（如 `D:\Ai\Qwen4-35B-GSQ-RCO-Portable`）不存在且名称含 `Qwen4`/`Portable` 时，会自动回退到同级的 `Qwen4-Universal-Portable` 或默认目录并记录 warning。
  - `Strata模型`：来自便携版 `config\models.json`（如 `uncensored-q4` / `uncensored-iq2xs` / `gsq-rco-q2` / `gsq-rco-q4`）；`跟随便携版默认` 表示按 `launcher.settings.json` 的 `last_model`/`default_model` 解析。
  - `Strata启动档位`：默认 `64k-df2`；档位来自便携版 `config\models.json` 各模型 tiers（`128k`/`128k-df2`/`64k`/`64k-df2`/`256k`/`256k-df2`，其中 `64k-df2`/`256k-df2` 在便携包中标记为实验/未实测）；`跟随便携版默认` 按 `launcher.settings.json` 的 `last_profile_by_model`/`last_profile`/`default_profile`/`recommended_profile` 解析。
  - 切换模型或档位时，节点检测到 state 的 `model_id`/`profile` 不同会先 `-Action stop -Force` 再以 `-ModelId <model> -ProfileId <tier>` 启动新服务（不会在旧服务上强行重启）。
  - `Strata自动启动`（默认 True）：服务未运行时自动执行 Launcher 启动并 `/load`。
  - `Strata用后卸载`（默认 True）：调用完成后 `/unload` 释放显存，服务进程保留，下次直接 `/load`。
- 原理：`strata_runtime.py` 在每次使用前先清空 ComfyUI 已加载模型和显存/内存，避免与 Qwen4 争显卡；服务地址 `http://127.0.0.1:8095`，请求 `/v1/chat/completions` 并带 JSON Schema 结构化输出（YuE2：`yue2-composer`，ACE：`ace_composer`）。

### 2. Qwen4 Strata 提示词优化器（通用）
- 输入：`提示词`、`目标类型`（通用图像 / 通用视频 / 通用音乐 / 自定义）、`seed`、`max_tokens`（默认 2048）、`temperature`、`重试次数`，以及 Strata 目录/模型/档位/自动启动/用后卸载；可选 `总体思路`、`自定义系统提示词`、`自定义JSON结构`、`参考图片`（以 data URL 传给 qwen4 多模态接口）。
- 输出：
  - `优化提示词`：可直接接 PreviewAny / SaveText / 下游节点。
  - `结构化结果JSON`：按目标类型返回（通用图像：`优化提示词`/`负面提示词`/`要点`；通用视频：`优化提示词`/`镜头与运动`/`时长建议`/`要点`；通用音乐：`优化提示词`/`风格描述`/`歌词`/`要点`；自定义：按 `自定义JSON结构` 定义校验并返回）。
- 默认档位 `64k-df2`，model alias 为 `qwen4-prompt-optimizer`。

### 3. 依赖与排查
- 需要 Windows PowerShell 与便携版 `core\Launcher.ps1`（`-Action start -ModelId <model> -ProfileId <tier> -NoBrowser -Json` / `-Action stop -Force`）；健康检查 `GET http://127.0.0.1:8095/health`。旧版单模型便携包（无 `config\models.json`）仍按 `config\model.json`/`config\profiles.json` 单模型方式兼容。**该 Strata 便携后端为 Windows 专用**；Ubuntu/Linux 下用第十二节的 `ACE 提示词合成器（Ubuntu）` 及其 `Qwen4 Strata（LMR 启动）` 后端，无需 PowerShell。
- 首次会加载 Qwen4 35B 模型，是必然的几十秒级等待；任务结束后默认卸载显存、保留服务进程。
- 离线自测：`python -m py_compile strata_runtime.py qwen4_nodes.py nodes.py __init__.py`；在线验证可直接在画布中运行节点（输出接 PreviewAny / SaveText 查看）。

### 4. 目录结构新增文件
- `strata_runtime.py`：Strata 服务生命周期管理（启动/停止/加载/卸载/聊天/JSON Schema 映射）。
- `qwen4_nodes.py`：`Qwen4StrataPromptOptimizer` 节点。

---

## 十二、ACE 提示词合成器（Ubuntu）

由 `ace_ubuntu_nodes.py` 注册 **ACE 提示词合成器（Ubuntu）**（节点类型 ID `AceMusicPromptComposerUbuntu`，分类 `ace tools`，Windows/Linux 均注册），输出仍是 `Caption` / `Lyrics` / `时长`。它复用 Windows 版 `AceMusicPromptComposer` 的提示词构造、JSON 校验、原歌词约束与重试逻辑，**只替换引擎连接层**；不修改 `nodes.py` / `strata_runtime.py`，原有 Windows 节点行为不变。

### 1. 三种本机后端（`LLM后端`）

| 后端 | 说明 | 需要的配置 |
| --- | --- | --- |
| `ComfyUI 内嵌（llama-cpp-python）`（默认） | 沿用 `YuE2PromptComposer._acquire` 的进程内 llama-cpp-python | 当前 Python 环境装 `llama-cpp-python`；用 `llm_model` / `自定义LLM路径` |
| `外部 llama.cpp（LMR 启动）` | 由本机 [local-models-router](https://github.com/) 的 `LlamaRouterManager` 启动/加载 llama-server 路由 | `LMR外部模型` 下拉或 `自定义LMR外部模型ID` |
| `Qwen4 Strata（LMR 启动）` | 由 LMR 的 `Gateway.ensure_route` 启动所选 strata 路由，走其 OpenAI 兼容端点 | `LMR_Strata路由` 下拉或 `自定义LMR_Strata路由ID` |

- `LMR项目目录`：默认 `/home/zhan/projects/dsh/ubuntuSet/local-models-router`，可用环境变量 `LMR_PROJECT_DIR` 覆盖，也可在节点上改（目录需含 `lmr` 包与 `data/config.json`）。
- `LMR自动启动`（默认 True）：外部引擎未运行时由节点自动启动；关闭则要先手动起服务。
- `LMR用后释放`（默认 True）：外部 llama 用后卸载本次模型（路由进程保留）；Strata 用后 `/unload` 释放显存。
- 两个外部后端按 LMR 单引擎策略，在加载新引擎前释放其它 LMR 引擎占用的显存。
- 该节点**不读** `Strata工具包目录` / `Strata启动档位` / PowerShell 便携版启动器；Windows 版 `Qwen4 Strata（本机便携版）` 后端在 Linux 上不用。

### 2. 翻唱结构对齐改进（两平台通用）

`ace_cover_audio.py` / `ace_lrc.py` 现在会解析 SheetSage2 ABC 头里的 `% @time: start-end` 注释，把**真实时间轴**写入 `structure_hint`（`原曲时间轴：[label start-end s / ...]`）；若 ABC 中没有 `% @time:`（官方 ComfyUI 核心的 `score_to_abc` 当前只写 `% label`，`@time` 注释来自本地打过补丁/定制的核心），则用段落小节数 × BPM/拍号换算估算每段起止时间并同样写入 `structure_hint`。LRC 转结构歌词时按该时间轴切段，边界前 2 秒内的首句归入新段，并扩充了段标签映射（`preshot`→`Intro`、`post-chorus`→`Post-Chorus`、`interlude`/间奏→`Interlude`、`rap`、`instrumental` 统一等）。这两项改进对 Windows / Ubuntu 两套 ACE 节点同样生效。

### 3. 验证

```bash
python3 -m py_compile __init__.py ace_ubuntu_nodes.py ace_cover_audio.py ace_lrc.py
python3 _ace_cover_audio_test.py
python3 _ace_lrc_test.py
```

---

## 十三、YuE2 提示词合成器（Ubuntu / Windows）

由 `yue2_platform_nodes.py` 从原 **YuE2 提示词合成器**（`YuE2PromptComposer`）拷贝出两份，注册在 `yue2 tools` 分类，输出仍为 `音乐描述` / `歌词` / `时长`。两份节点的业务提示词、参考图注入、重试与 `composer.parse_and_validate()` 校验规则与原节点完全一致（Windows 版直接继承 `YuE2PromptComposer.compose`），**只替换「LLM 引擎及模型选择」部分**：

| 节点显示名 | 类型 ID | LLM 引擎及模型选择对齐 |
| --- | --- | --- |
| `YuE2 提示词合成器（Ubuntu）` | `YuE2PromptComposerUbuntu` | `ACE 提示词合成器（Ubuntu）`：内嵌 / `外部 llama.cpp（LMR 启动）` / `Qwen4 Strata（LMR 启动）`，含 `LMR项目目录`、`LMR外部模型`、`LMR_Strata路由`、`LMR自动启动`、`LMR用后释放`、`自定义LMR外部模型ID`、`自定义LMR_Strata路由ID` |
| `YuE2 提示词合成器（Windows）` | `YuE2PromptComposerWindows` | `ACE 提示词合成器（Windows）`：内嵌 / `外部 llama.cpp（llama-server.exe）` / `Qwen4 Strata（本机便携版）`，含 `Strata工具包目录`、`Strata模型`、`Strata启动档位`、`Strata自动启动`、`Strata用后卸载` |

- 两个节点在 Windows 与 Linux 均注册；按所在平台选用对应变体即可（原 `YuE2 提示词合成器` 保持不变，旧工作流不受影响）。
- Ubuntu 变体的内嵌后端调用 `YuE2PromptComposer._acquire` 时**不传 `ACE_MODEL_ALIAS`**，仍使用 YuE2 的 `{"style","lyrics"}` GBNF grammar，不会误用 ACE 的 `{"Caption","Lyrics"}` grammar。
- 两个外部 LMR 后端支持 `LMR用后释放`，内嵌后端沿用 `release_resources()`，其它显存释放策略与 ACE Ubuntu 节点一致。
- 验证：`python3 -m py_compile __init__.py yue2_platform_nodes.py`，并检查 `NODE_CLASS_MAPPINGS` 中上述两个类型 ID 与对应 `INPUT_TYPES()`。

## 十四、更新说明

### 2026-12-23（YuE2 Ubuntu / Windows 变体与四处同步）
- 新增 `yue2_platform_nodes.py`：**YuE2 提示词合成器（Ubuntu）**（`YuE2PromptComposerUbuntu`）与 **YuE2 提示词合成器（Windows）**（`YuE2PromptComposerWindows`），业务提示词与输出键不变；LLM 引擎及模型选择分别对齐 `AceMusicPromptComposerUbuntu` 与 `AceMusicPromptComposer`，在 `__init__.py` 注册。
- 四处代码/文档同步：GitHub `ComfyUI-zjc-tools/yue2-prompt-composer/`、项目目录 `/run/media/zhan/d/Projects/dsh/yue2/yue2-prompt-composer/`、Ubuntu via 实例、Windows ComfyUI-video 实例；同步跳过按机器维护的 `llama_server_config.json` / `model_paths.json` 与日志。

### 2026-12-22（ACE ABC `@time` 核心补丁说明）
- 文档补充 SheetSage2 `% @time:` 时间轴差异：官方 0.49.x 默认只输出 `% label`，Ubuntu 的精确时间是本地核心补丁（不是官方更新）；Windows 实例已应用同补丁并备份为 `sheetsage2_abc.py.bak-20261222`，其它实例需各自应用；节点保留无补丁时的估算回退。详见 README 第九节与 INSTALL。
- 已记录验证结果：打补丁后 ABC 输出 `% @time: 0.010-20.800` 等精确段落区间，`structure_hint` 使用精确时间轴；未打补丁时估算 intro 为 `0.000-20.241s`。

### 2026-12-22（structure_hint 无 `@time` 时的时间轴回退）
- `ace_cover_audio.py`：新增 `abc_structure_sections()` 与 `estimated_abc_structure_timeline()`；当 SheetSage2 ABC 没有 `% @time:` 注释时，`structure_hint` 按段落小节数、BPM 与拍号（`numerator/denominator`）估算每段起止时间，输出 `原曲时间轴：[label start-end s / ...]`，不再丢失时间信息。
- 根因：官方 ComfyUI 0.49.x 的 `comfy/audio_encoders/sheetsage2_abc.py`（`score_to_abc`）只输出 `% label` 注释，不输出 `% @time:`；若 Ubuntu 的 ABC 带 `% @time:`，说明该机核心被本地修改/打过补丁，而非官方 0.49.3 自带行为。
- 更新 `_ace_cover_audio_test.py`，覆盖无 `@time` 的 4/4 与 6/8 估算时间轴。

### 2026-12-22（旧 Strata 目录自动回退）
- `strata_runtime.toolkit_dir` 增加旧工作流目录回退：当保存的旧版便携包目录（如 `D:\Ai\Qwen4-35B-GSQ-RCO-Portable`）不存在时，自动尝试同级 `Qwen4-Universal-Portable` 及默认目录（需含有效 `config\models.json` 或 `config\model.json`），并记录 warning。
- 修复 `ace-cover-lyrics` 工作流因旧目录 `D:\Ai\Qwen4-35B-GSQ-RCO-Portable` 报 `Qwen4 Strata 便携包目录不存在` 的问题；同步更新工作流目录为 `D:\Ai\Qwen4-Universal-Portable`。

### 2026-12-22（Ubuntu 节点跨平台注册）
- `__init__.py` 取消 Linux 平台限制：**ACE 提示词合成器（Ubuntu）**（`AceMusicPromptComposerUbuntu`）现在在 Windows 与 Linux 均注册。Linux 原生沿用三种后端；Windows 下可直接使用 `ComfyUI 内嵌（llama-cpp-python）` 后端，LMR 外部 llama / Strata 后端需将 `LMR项目目录` 指向本机 local-models-router 目录。
- 现有 Windows ACE 节点与 YuE2 / Qwen4 节点保持不变。

### 2026-12-22（跨平台同步）
- 合并 Ubuntu 本机版到主线：新增 `ace_ubuntu_nodes.py`（`AceMusicPromptComposerUbuntu`），`__init__.py` 曾仅在 Linux 注册；Windows 节点集合与行为不变。
- `llama_server_config.json` / `model_paths.json` 明确为**按机器各自维护的本地配置**：Windows 保留 `D:\Ai\llamacpp\llama-server.exe`，Ubuntu 留空走内嵌/LMR。同步代码时不要跨机覆盖。
- `ace_cover_audio.py` / `ace_lrc.py` 新增 ABC `% @time:` 真实时间轴解析与 LRC 结构对齐改进；扩充段标签映射；更新对应离线测试。
- 文档补齐 Ubuntu 安装、三种后端、LMR 目录/环境变量与两平台配置差异说明。

### 2026-12-22
- 适配新版 `Qwen4-Universal-Portable`（V2.0）多模型便携包：新增 `Strata模型` 选择；档位按选中模型从 `config\models.json` 的 tiers 读取；模型/档位与当前实例不同时会先 `-Action stop -Force` 再按 `-ModelId <model> -ProfileId <tier>` 启动；旧版单模型便携包（无 `config\models.json`）仍按 `config\model.json`/`config\profiles.json` 兼容。
- YuE2、ACE（Windows）、Qwen4 通用提示词优化器三个节点均支持选择 Strata 模型；Strata 默认目录更新为 `D:\Ai\Qwen4-Universal-Portable`，默认档位仍为 `64k-df2`。
- 新增三种 LLM 后端：`ComfyUI 内嵌（llama-cpp-python）`、`外部 llama.cpp（llama-server.exe）`、`Qwen4 Strata（本机便携版）`。
- 新增通用节点 **Qwen4 Strata 提示词优化器（通用）**（`Qwen4StrataPromptOptimizer`），支持通用图像/视频/音乐/自定义目标类型与 JSON Schema 结构化输出。
- ACE 提示词合成器标记为 Windows 专用（节点显示名 `ACE 提示词合成器（Windows）`）；ACE 翻唱严格模式增强段落/句数/每句字数约束及自动重试；补充对应模板与 README 说明。
