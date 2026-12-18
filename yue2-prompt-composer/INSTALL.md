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

画布上会同时出现 **ACE 提示词合成器** 与 **ACE LLAMA参数**，与 YuE2 两个节点并存。ACE 节点输出 `Caption` / `Lyrics` / `时长`，连到 ACE 基础生成工作流即可；模板在 `templates_ace/`，不需要额外 Python 依赖。契约与边界见 [ACE_ADAPTER.md](ACE_ADAPTER.md)。

## 验证

改完代码或模板后，可在仓库根目录离线跑冒烟测试（无需 ComfyUI 启动）：

```powershell
python -m py_compile composer.py llama_runtime.py nodes.py __init__.py
python _ace_smoke_test.py
```

输出 `ACE adapter smoke test: PASS` 表示 ACE 节点注册、grammar、Caption/Lyrics 校验与 YuE2 回归检查均通过。
