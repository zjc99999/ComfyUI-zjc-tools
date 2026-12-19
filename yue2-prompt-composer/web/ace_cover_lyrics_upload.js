// Add "上传" buttons to the ACE text-loader nodes:
//   - AceCoverLoadLyricsTxt          -> 歌词文件
//   - AceCoverLoadCaptionLyricsTxt   -> 文件（风格 + 歌词 txt）
// Uploads go through ComfyUI's stock /upload/image endpoint (it accepts any
// extension) into ComfyUI/input/<subfolder>/, then the uploaded file is added
// to the combo and selected. Button widgets are non-serializing, so existing
// workflows keep their widgets_values indices and API prompts stay clean.
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const TARGETS = [
  {
    node: "AceCoverLoadLyricsTxt",
    combo: "歌词文件",
    button: "上传歌词文件",
    subfolder: "ace_lyrics",
    accept: ".txt,.lrc,text/plain",
    valuePrefix: "",
    tooltip: "上传 .txt / .lrc 歌词到 ComfyUI/input/ace_lyrics 并自动选中。",
    successLabel: "歌词已上传",
  },
  {
    node: "AceCoverLoadCaptionLyricsTxt",
    combo: "文件",
    button: "上传风格歌词文件",
    subfolder: "ace_caption_lyrics",
    accept: ".txt,.md,text/plain",
    valuePrefix: "input/",
    tooltip:
      "上传含【1. 歌曲风格】/【2. 歌词】的 .txt / .md 到 ComfyUI/input/ace_caption_lyrics 并自动选中。",
    successLabel: "风格歌词文件已上传",
  },
];

function pickFile(accept, onPicked) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = accept;
  input.style.display = "none";
  document.body.appendChild(input);
  const cleanup = () => input.remove();
  input.addEventListener("change", () => {
    const file = input.files && input.files[0];
    cleanup();
    if (file) onPicked(file);
  });
  input.addEventListener("cancel", cleanup);
  input.click();
}

function asComboPath(data, valuePrefix) {
  const name = String(data?.name || "").replaceAll("\\", "/");
  if (!name) throw new Error("上传成功但没有返回文件名");
  const sub = String(data?.subfolder || "")
    .replaceAll("\\", "/")
    .replace(/^\/+|\/+$/g, "");
  const relative = sub ? `${sub}/${name}` : name;
  // The caption/lyrics loader lists files with an output/ or input/ prefix;
  // the lyrics-only loader lists paths relative to input/ directly.
  return `${valuePrefix}${relative}`;
}

function installUploadButton(node, config) {
  const combo = node.widgets?.find((widget) => widget.name === config.combo);
  if (!combo) return;

  const button = node.addWidget("button", config.button, "", () => {
    pickFile(config.accept, async (file) => {
      try {
        const body = new FormData();
        body.append("image", file, file.name);
        body.append("overwrite", "true");
        body.append("type", "input");
        body.append("subfolder", config.subfolder);
        const resp = await api.fetchApi("/upload/image", { method: "POST", body });
        if (!resp.ok) {
          throw new Error((await resp.text()) || `上传失败 (${resp.status})`);
        }
        const value = asComboPath(await resp.json(), config.valuePrefix);

        const values = combo.options?.values;
        if (Array.isArray(values)) {
          if (!values.includes(value)) values.push(value);
        } else if (combo.options) {
          combo.options.values = [value];
        }
        combo.value = value;
        combo.callback?.(value);
        app.graph?.setDirtyCanvas?.(true, true);
        node.setDirtyCanvas?.(true, true);
        console.info(`[Yue2] ${config.successLabel}：${value}`);
      } catch (error) {
        console.error("[Yue2] 文件上传失败", error);
        button.name = "上传失败（详见控制台）";
        setTimeout(() => {
          button.name = config.button;
          node.setDirtyCanvas?.(true, true);
        }, 2500);
        node.setDirtyCanvas?.(true, true);
      }
    });
  });
  button.serialize = false; // keep workflow widgets_values indices stable
  if (button.options) {
    button.options.tooltip = config.tooltip;
    button.options.serialize = false; // keep it out of the API prompt inputs
  }
}

app.registerExtension({
  name: "Yue2.AceCoverTextUpload",

  beforeRegisterNodeDef(nodeType, nodeData) {
    const config = TARGETS.find((target) => target.node === nodeData?.name);
    if (!config) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function (...args) {
      const result = onNodeCreated?.apply(this, args);
      installUploadButton(this, config);
      return result;
    };
  },
});
