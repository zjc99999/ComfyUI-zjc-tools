# ACE Music V1 Flash 适配说明

本文件记录 `yue2-prompt-composer` 中 ACE 适配层的设计与边界。YuE2 节点保持原样，ACE 作为并行节点新增。

## 1. 为什么需要适配层

ACE Music V1 Flash 的提示词契约与 YuE2 不兼容：

| 项目 | YuE2 | ACE Music V1 Flash |
| --- | --- | --- |
| 输出字段 | `style` / `lyrics`（小写） | `Caption` / `Lyrics`（首字母大写） |
| Caption | 12–50 英文词，固定槽位，禁调性/拍号 | 英文单行自由描述，必填非空，可写 BPM/调性/拍号，非英文歌词要点名语言 |
| Lyrics 标签 | 固定英文标签集，至少 2 个 | 任意 `[...]` 标签独占行，空=纯音乐，仅标签→`[Instrumental]` |
| 语言 | 独立「中文/英文」下拉 | 无独立字段；从 plan 或 Caption 文本判断 |
| plan/abc | 不相关 | 基础图节点 6 自动生成；翻唱图节点 19/20 外部提供 |
| 长度上限 | 无 | `Caption + Lyrics ≤ 4096` 字符 |
| 时长 | 20–900 秒 | 0.08–600 秒 |

因此没有覆盖 YuE2 的实现，而是新增独立的 grammar、模板、校验器和节点。

## 2. 实现位置

| 文件 | ACE 相关改动 |
| --- | --- |
| `llama_runtime.py` | 新增 `JSON_GRAMMAR_ACE`、`ACE_MODEL_ALIAS`、`grammar_for_alias()`；`LlamaServer` 增加 `alias` 并据此选择 grammar；Manager key 纳入 alias |
| `composer.py` | 新增 `ACE_*` 常量、语言表（ACE 官方 30 语种）、`ace_build_*_prompt()`、`ace_extract_json()`、`ace_validate_caption()`、`ace_validate_lyrics()`、`ace_parse_and_validate()` |
| `nodes.py` | 新增 `AceMusicPromptComposer` / `AceLlamaParams`；`_acquire()` 增加可选 alias 参数 |
| `templates_ace/` | `歌曲创作.md` / `翻唱.md` / `纯音乐.md` |
| `__init__.py` / `README.md` / `INSTALL.md` | 注册与文档 |

## 3. 节点契约

**ACE 提示词合成器** 输出：

1. `Caption` (STRING)：非空英文声音描述；非英文歌词时必须点名语言；`Caption + Lyrics ≤ 4096`。
2. `Lyrics` (STRING)：结构标签独占行；空字符串表示纯音乐；纯音乐模式只保留标签行。
3. `时长` (FLOAT)：10–600 秒，直连 ACE 工作流的 `Maximum duration`。

制作类型：

| ACE 节点制作类型 | 行为 |
| --- | --- |
| 歌曲创作 | 生成自由 Caption + 带结构标签歌词；plan/abc 交给 ACE 节点 6 |
| 纯音乐 | Caption 只描述器乐；Lyrics 只输出标签行（ACE 内部转 `[Instrumental]`） |
| 翻唱 | 只生成风格与对齐原曲字数的歌词；abc/plan 必须来自参考音频转谱（节点 19/20） |

节点菜单分类：YuE2 两个节点为 `yue2 tools`，ACE 两个节点为 `ace tools`。`CATEGORY` 只影响 ComfyUI 菜单/搜索分组，工作流按类名引用节点，改分类不需要迁移旧工作流。

## 4. 明确不做的事

- 不在本节点生成 `plan` / `abc` / `bpm` / `key` 字段；GBNF grammar 只允许 `Caption` 和 `Lyrics`。
- 不做参考音频转谱：翻唱的 SheetSage2 + MERT 流程不在本插件范围内。
- 不做 DSH 插件封装：本目录仍是 ComfyUI 自定义节点包，没有 DSH manifest/tool/UI。
- 不修改原 YuE2 节点的输出键、模板或校验规则。

## 5. 验证方式

- `python -m py_compile composer.py llama_runtime.py nodes.py __init__.py`
- 用桩模块注入 `comfy.model_management` / `folder_paths` 后导入包，检查 `NODE_CLASS_MAPPINGS` 的 4 个键及 `AceMusicPromptComposer.INPUT_TYPES()` 可构造。
- 直接调用 `composer.ace_parse_and_validate()` 校验样例 JSON 的 Caption/Lyrics/4096 字符上限/纯音乐标签行为。
