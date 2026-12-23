# ACE Music V1 Flash 适配说明

本文件记录 `yue2-prompt-composer` 中 ACE 适配层的设计与边界。YuE2 节点保持原样，ACE 作为并行节点新增。Windows 使用 `AceMusicPromptComposer`；`AceMusicPromptComposerUbuntu` 现在在 Windows 与 Linux 均注册，二者共用同一套提示词构造、JSON 校验与重试逻辑，仅引擎连接层不同。

## 1. 为什么需要适配层

ACE Music V1 Flash 的提示词契约与 YuE2 不兼容：

| 项目 | YuE2 | ACE Music V1 Flash |
| --- | --- | --- |
| 输出字段 | `style` / `lyrics`（小写） | `Caption` / `Lyrics`（首字母大写） |
| Caption | 12–50 英文词，固定槽位，禁调性/拍号 | 英文单行自由描述，必填非空，可写 BPM/调性/拍号，非英文歌词要点名语言 |
| Lyrics 标签 | 固定英文标签集，至少 2 个 | 任意 `[...]` 标签独占行，空=纯音乐，仅标签→`[Instrumental]` |
| 语言 | 独立「中文/英文」下拉 | 无独立字段；从 plan 或 Caption 文本判断 |
| plan/abc | 不相关 | 基础图由 ACE 自动生成；翻唱由 `AceCoverAudioToScorePlan` 从 MP3 转谱提供 |
| 长度上限 | 无 | `Caption + Lyrics ≤ 4096` 字符 |
| 时长 | 20–900 秒 | 0.08–600 秒 |

因此没有覆盖 YuE2 的实现，而是新增独立的 grammar、模板、校验器和节点。

## 2. 实现位置

| 文件 | ACE 相关改动 |
| --- | --- |
| `llama_runtime.py` | 新增 `JSON_GRAMMAR_ACE`、`JSON_GRAMMAR_ACE_CAPTION`、`ACE_MODEL_ALIAS`、`grammar_for_alias()`；`LlamaServer` 增加 `alias` 并据此选择 grammar；Manager key 纳入 alias；进程内 python shim 用 `LlamaGrammar.from_string()` 包装 GBNF，且 `chat()` 不再发送 `response_format`（会被 llama_cpp 用来覆盖 GBNF） |
| `composer.py` | 新增 `ACE_*` 常量、语言表（ACE 官方 30 语种）、`ace_build_*_prompt()`、`ace_extract_json()`、`ace_validate_caption()`、`ace_validate_lyrics()`、`ace_parse_and_validate()`；校验器拒绝 `...` 占位符 |
| `nodes.py` | 新增 `AceMusicPromptComposer` / `AceLlamaParams`；`_acquire()` 增加可选 alias 参数；翻唱严格模式按“已确认原结构则对齐，未确认则纯歌词无标签”生成二创新词 |
| `ace_cover_audio.py` / `ace_lrc.py` | MP3→ABC/plan 头部解析；`structure_hint` 输出 ABC 段落结构与时间轴（优先 `@time`，官方核心默认不输出 `@time` 时按小节数+BPM/拍号估算；精确时间来自本地核心补丁，见 README 第九节）；LRC 时间轴解析、按 ABC 时间轴与结构补 `[Verse]`/`[Chorus]` 标签（两平台通用） |
| `ace_ubuntu_nodes.py` | `AceMusicPromptComposerUbuntu`：复用 Windows 版提示词/校验/重试，引擎换成内嵌 llama-cpp-python / 外部 llama.cpp（LMR 启动）/ Qwen4 Strata（LMR 启动）三种本机后端；跨平台注册（Linux 原生适用，Windows 可用内嵌后端或配置 LMR 目录） |
| `yue2_platform_nodes.py` | `YuE2PromptComposerUbuntu` / `YuE2PromptComposerWindows`：YuE2 业务提示词与 `style`/`lyrics` 校验不变，仅把 `LLM后端` 及模型选择分别对齐 `AceMusicPromptComposerUbuntu` 与 `AceMusicPromptComposer`（见 README 第十三节）；Ubuntu 变体内嵌后端不传 `ACE_MODEL_ALIAS` |
| `web/ace_cover_lyrics_upload.js` | 两个 ACE 文件读取节点的「上传」按钮，上传到 `input/ace_lyrics/` 与 `input/ace_caption_lyrics/` |
| `templates_ace/` | `歌曲创作.md` / `翻唱.md` / `纯音乐.md` |
| `__init__.py` / `README.md` / `INSTALL.md` | 注册与文档 |

## 3. 节点契约

**ACE 提示词合成器** 输出：

1. `Caption` (STRING)：非空英文声音描述；非英文歌词时必须点名语言；纯音乐时仅描述器乐；`Caption + Lyrics ≤ 4096`。
2. `Lyrics` (STRING)：非纯音乐时结构标签独占行，空字符串表示纯音乐；纯音乐模式固定返回空字符串（ACE 内部转 `[Instrumental]`）。
3. `时长` (FLOAT)：10–600 秒，直连 ACE 工作流的 `Maximum duration`。

制作类型（Windows `AceMusicPromptComposer` 与 Ubuntu `AceMusicPromptComposerUbuntu` 共用同一套规则）：

| ACE 节点制作类型 | 行为 |
| --- | --- |
| 歌曲创作 | 生成英文 Caption + 带 ACE 结构标签歌词；参考歌词可确认结构时按该结构的标签/顺序/段落数/每段句数/每句字数范围对齐，无结构时把参考歌词仅作主题/情绪参考并按 ACE 歌曲创作模板自拟标签化结构，不得输出无标签纯歌词；plan/abc 交给 ACE 节点 6 |
| 纯音乐 | 不生成歌词，只按主题思想生成英文器乐 Caption（允许 instrumental/no vocals/vocal-free，禁止其他人声/演唱/歌声/歌词描述）；Lyrics 固定空字符串 |
| 翻唱 | 生成风格与歌词；abc/plan 来自 `AceCoverAudioToScorePlan`。可把该节点的 `caption` 输出接到「思路」，让 LLM 按解析出的调性/速度/拍号生成 Caption。参考歌词有完整明确段落标签时按已确认结构输出标签化歌词并二创新词；无结构标签时只输出无标签纯歌词（严格模式对齐原歌词句数与每句字数范围，约 ±20% 至少 ±1 字；宽松模式自由改写） |

**歌词结构、严格 / 宽松模式**：

- `参考歌词`（可选 STRING）：原歌词 txt，可接 `AceCoverLoadLyricsTxt` / `AceCoverLoadCaptionLyricsTxt` / `AceCoverLrcToStructuredLyrics`；纯音乐模式忽略。
- 参考歌词是否带 ACE 可识别结构标签（`[Verse]`/`[Chorus]` 等）只由参考歌词本身决定，**不受 `严格约束原歌词` 开关影响**。
- `严格约束原歌词`（BOOLEAN，默认 `True`）：
  - `True`：LLM 同时生成 Caption 与 Lyrics。已确认结构时只把段落/句数/每句字数范围统计成结构模板 + `主题思想` 交给模型，不提供原词正文，要求标签/顺序/每段句数对齐并原创新词；翻唱未确认结构时要求无标签纯歌词并对齐原歌词句数与每句字数范围；歌曲创作未确认结构（含无参考歌词）时按 ACE 模板自拟标签化结构。生成结果会查重，三字片段重合≥35% 或最长相同片段≥16 字判为照抄并重试；已确认结构重试后仍未对齐时保留当前带 ACE 标签歌词并记录警告（不再剥离标签），未确认结构的纯歌词重试后仍未对齐时保留纯歌词并警告。
  - `False`：LLM 同时生成 Caption 与 Lyrics；参考歌词正文可作为主题/情绪参考发给模型，不强制字数/断句/段落对齐（翻唱未确认结构仍要求无标签纯歌词；歌曲创作无结构仍要求带 ACE 标签），但仍会做照抄检测（宽松模式仅记录警告，不因照抄重试）。

**Ubuntu 节点**：`AceMusicPromptComposerUbuntu` 的 `Caption` / `Lyrics` / `时长` 契约与上面完全相同（同一套 grammar、模板、校验器）；差异只在 `LLM后端` 的可选项与本机 LMR 相关输入，见 README 第十二节。它不读 Windows 路径的 `llama_server_config.json` / `model_paths.json` / PowerShell 便携启动器。

节点菜单分类：YuE2 两个节点为 `yue2 tools`，ACE 两个节点（含 Ubuntu 版）为 `ace tools`。`CATEGORY` 只影响 ComfyUI 菜单/搜索分组，工作流按类名引用节点，改分类不需要迁移旧工作流。

## 4. 明确不做的事

- 不在本节点生成 `plan` / `abc` / `bpm` / `key` 字段；GBNF grammar 只允许 `Caption` 和 `Lyrics`。
- 不在提示词节点里做参考音频转谱：SheetSage2 转 ABC/plan 由独立的 `AceCoverAudioToScorePlan` 完成，提示词节点只消费其 `caption` 输出来生成风格与歌词。
- 不做 DSH 插件封装：本目录仍是 ComfyUI 自定义节点包，没有 DSH manifest/tool/UI。
- 不修改原 YuE2 节点的输出键、模板或校验规则。
- 严格模式下不把原词正文喂给 LLM：歌词按结构模板+主题重新创作，并做原词查重防止照抄；Caption 与 Lyrics 均由 LLM 生成。
- 不用 `response_format=json_object`：llama_cpp 会用它覆盖 GBNF，导致漏字段或 `...` 占位符。

## 5. 验证方式

- `python -m py_compile composer.py llama_runtime.py nodes.py __init__.py ace_ubuntu_nodes.py yue2_platform_nodes.py ace_cover_audio.py ace_lrc.py`
- 用桩模块注入 `comfy.model_management` / `folder_paths` 后导入包，检查 `NODE_CLASS_MAPPINGS` 及 `AceMusicPromptComposer.INPUT_TYPES()` 可构造。
- 直接调用 `composer.ace_parse_and_validate()` 校验样例 JSON 的 Caption/Lyrics/4096 字符上限/纯音乐标签行为，以及 `...` 占位符被拒绝。
- 离线测试：`python _ace_smoke_test.py`、`python _ace_cover_audio_test.py`、`python _ace_lrc_test.py`。
- 端到端验证：用 `AceMusicPromptComposer`（制作类型=翻唱、严格模式、接 `参考歌词`）跑一次，确认：已确认结构时输出段落标签/顺序/每段句数与参考一致、每句字数落在允许范围；未确认结构时输出不含任何 `[...]` 结构标签的纯歌词，且句数与每句字数落在参考允许范围（重试次数用尽仍未对齐时保留当前无结构结果并记录警告）。

## 6. SheetSage2 `% @time:` 来源说明

官方 ComfyUI 0.49.x 的 `comfy/audio_encoders/sheetsage2_abc.py`（`score_to_abc`）只输出 `% label`，不输出 `% @time:`；Ubuntu 上 ABC 的精确时间轴来自该核心的本地补丁，不是官方更新。节点会解析 `@time` 计算真实时间轴，缺失时按小节数+BPM/拍号估算。给目标 ComfyUI 核心应用同一补丁并重启即可获得精确时间；当前 Windows 实例已应用并备份为 `sheetsage2_abc.py.bak-20261222`。补丁细节、验证与升级恢复方法见 README 第九节与 INSTALL。
