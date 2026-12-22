# ComfyUI-zjc-tools

自研 ComfyUI 工具/节点的集中存放仓库。

## 组织约定

**一个工具插件 = 一个顶层文件夹**，文件夹名即插件名。例如：

```
ComfyUI-zjc-tools/
├── README.md                   本说明（插件清单）
├── yue2-prompt-composer/       YuE2 / ACE 提示词合成器 + ACE 翻唱工具
│   ├── README.md               每个工具自带完整说明文档
│   ├── INSTALL.md              安装说明
│   ├── ACE_ADAPTER.md          ACE 翻唱适配说明（严格翻唱模式、歌词上传/路由）
│   ├── __init__.py
│   ├── nodes.py                节点定义（YuE2 / ACE / ACE翻唱 / 歌词上传路由）
│   ├── ace_ubuntu_nodes.py     Ubuntu/Linux 本机版 ACE 节点（跨平台注册，三种本机后端）
│   ├── qwen4_nodes.py          Qwen4 Strata 通用提示词优化器节点
│   ├── composer.py             prompt 合成逻辑
│   ├── llama_runtime.py        本地 GGUF + llama.cpp 运行时（内嵌 / 外部 llama-server）
│   ├── strata_runtime.py       Qwen4 Strata 便携服务生命周期管理与 JSON Schema 调用
│   ├── ace_cover_audio.py      MP3 → ABC/plan 音频转谱
│   ├── ace_lrc.py              LRC → 结构歌词
│   ├── model_paths.json
│   ├── llama_server_config.json
│   ├── templates/              YuE2 提示词模板
│   ├── templates_ace/          ACE 提示词模板
│   └── web/                    前端扩展（歌词上传等）
└── <下一个工具>/               后续插件照此格式新增
```

新增插件时：

1. 在仓库根目录建一个以插件名命名的文件夹；
2. 把整个插件目录（含 `README.md`、源码、配置、模板）放进去；
3. 在插件自己的 `README.md` 里写清用途、安装、参数、依赖、排障；
4. 提交到 `main` 分支。

这样每个插件自包含、互不干扰，仓库根目录始终只有一张"插件清单"。

## 当前插件

| 插件 | 说明 |
| --- | --- |
| [yue2-prompt-composer](yue2-prompt-composer/README.md) | 一套节点包多条生产线：① YuE2 提示词合成 → `style`（英文）/ `lyrics`（中英）/ `时长`（FLOAT）；② ACE Music V1 Flash 提示词合成 → Caption / Lyrics / 时长（Windows 节点 + **Ubuntu 本机版节点**，后者在 Windows/Linux 均注册，支持内嵌 llama-cpp-python / 外部 llama.cpp（LMR 启动）/ Qwen4 Strata（LMR 启动）三种本机后端；Windows 下可用内嵌后端，LMR 后端需配置 LMR 项目目录）；③ ACE 翻唱 → MP3 转 ABC/plan（SheetSage2）、LRC 转结构歌词、严格翻唱模式与歌词上传/路由节点（含 ABC `% @time:` 真实时间轴对齐；官方 ComfyUI 0.49.x 核心默认不输出 `@time`，Ubuntu 的精确时间来自本地核心补丁；无 `@time` 时按小节数+BPM/拍号估算时间轴，精确时间需给目标核心打同样补丁，详见插件 README 第九节）；④ Qwen4 Strata 通用提示词优化器（通用图像/视频/音乐/自定义）。LLM 后端三选一：ComfyUI 内嵌 `llama-cpp-python`、外部 `llama-server.exe`、Qwen4 Strata 便携版（适配 `Qwen4-Universal-Portable` V2.0 多模型/多档位，默认 `64k-df2`，Windows 专用）。`llama_server_config.json` / `model_paths.json` 为按机器各自维护的本地配置。支持四类制作类型、全局 LLM 注册表、参考图与容错 JSON 解析。详见 [ACE_ADAPTER.md](yue2-prompt-composer/ACE_ADAPTER.md) 与 [README.md](yue2-prompt-composer/README.md)。 |
