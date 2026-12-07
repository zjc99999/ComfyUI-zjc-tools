# 安装

本目录是 ComfyUI 自定义节点 `yue2-prompt-composer` 的源码 + git 仓库。

## 安装 / 更新

把整个目录复制（或软链接）到目标 ComfyUI 实例的 `custom_nodes/yue2-prompt-composer/`，重启 ComfyUI 即可。例如：

```
D:\Ai\00-ComfyUI-Instance\ComfyUI-video\ComfyUI\custom_nodes\yue2-prompt-composer\
D:\Ai\ComfyUI_windows_portable-old\ComfyUI\custom_nodes\yue2-prompt-composer\
```

本仓库已经同步到以上两个现有实例。更新时把仓库里改过的文件复制过去，重启 ComfyUI。

## 配置

- `model_paths.json`：登记额外的 GGUF 模型目录 / 绝对路径（可选）。
- `llama_server_config.json`：自定义 `llama-server.exe` 路径 + llama 高级启动参数（`extra_args` / `llama_kwargs`）；常用启动参数已做成节点输入，见 README「启动参数」。
- `templates/*.md`：每种制作类型的 system prompt，改风格写法无需动代码。

## 运行时优先级

1. `llama_server_config.json` 的 `llama_server_path`
2. 同目录 `qwen-h3-prompt` 节点的 `llama-server.exe`
3. 当前 ComfyUI Python 环境的 `llama-cpp-python`（进程内 HTTP shim）

节点每次结束都会强制卸载 LLM，释放显存给 YuE2。
