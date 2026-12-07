# ComfyUI-zjc-tools

自研 ComfyUI 工具/节点的集中存放仓库。

## 组织约定

**一个工具插件 = 一个顶层文件夹**，文件夹名即插件名。例如：

```
ComfyUI-zjc-tools/
├── README.md                   本说明
├── yue2-prompt-composer/       YuE2 提示词合成器（style/歌词/时长生成）
│   ├── README.md               每个工具自带完整说明文档
│   ├── __init__.py
│   ├── nodes.py
│   ├── composer.py
│   ├── llama_runtime.py
│   ├── model_paths.json
│   ├── llama_server_config.json
│   ├── INSTALL.md
│   └── templates/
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
| [yue2-prompt-composer](yue2-prompt-composer/README.md) | 一句话思路 → YuE2 的 `style`（英文）/ `lyrics`（中英）/ `时长`（FLOAT）；本地 GGUF + llama.cpp，支持四类制作类型、全局 LLM 注册表、参考图、容错 JSON 解析。 |
