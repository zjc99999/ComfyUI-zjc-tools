// Make TextJoinWithSource show only as many 文本N widgets as 拼接数量 requests.
// Hidden widgets stay in widgets_values so existing workflows keep their indices.
// Also compact the multiline textareas and let them be dragged taller/shorter.
import { app } from "../../scripts/app.js";

const NODE_NAME = "TextJoinWithSource";
const COUNT_WIDGET = "拼接数量";
const MAX_SEGMENTS = 16;
const STYLE_ID = "yue2-text-join-ui-style";

const CSS = `
/* Only touch this node; ComfyUI's stock textarea starts at min-h-16 (64px). */
div[data-node-type="TextJoinWithSource"] textarea {
  min-height: 2.25rem !important;
  height: 2.25rem;
  line-height: 1.25rem;
  resize: vertical !important;
  overflow-y: auto !important;
}
div[data-node-type="TextJoinWithSource"] [data-widget-name="来源标注"] input {
  min-height: 2rem;
}
`;

function injectStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  document.head.appendChild(style);
}

app.registerExtension({
  name: "Yue2.TextJoinWithSource.UI",

  init() {
    injectStyle();
  },

  beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== NODE_NAME) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function (...args) {
      const result = onNodeCreated?.apply(this, args);
      injectStyle();

      const countWidget = this.widgets?.find((w) => w.name === COUNT_WIDGET);
      const textWidgets = [];
      for (let i = 1; i <= MAX_SEGMENTS; i++) {
        const w = this.widgets?.find((widget) => widget.name === `文本${i}`);
        if (w) textWidgets.push(w);
      }
      if (!countWidget || textWidgets.length === 0) return result;

      const sync = () => {
        const requested = Number(countWidget.value);
        const visible = Number.isFinite(requested)
          ? Math.max(1, Math.min(MAX_SEGMENTS, Math.floor(requested)))
          : 1;
        textWidgets.forEach((widget, index) => {
          const hide = index >= visible;
          widget.hidden = hide;
          if (widget.options) widget.options.hidden = hide;
        });
        // Recompute instead of Math.max so lowering 拼接数量 can shrink the node.
        const computed = this.computeSize?.();
        if (computed) this.setSize?.([this.size[0] || computed[0], computed[1]]);
        this.setDirtyCanvas?.(true, true);
      };

      const countCallback = countWidget.callback;
      countWidget.callback = function (...values) {
        const value = countCallback?.apply(this, values);
        sync();
        return value;
      };

      const onConfigure = this.onConfigure;
      this.onConfigure = function (...config) {
        const value = onConfigure?.apply(this, config);
        sync();
        return value;
      };

      sync();
      return result;
    };
  },
});
