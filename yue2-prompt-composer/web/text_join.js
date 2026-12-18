// Make TextJoinWithSource show only as many 文本N widgets as 拼接数量 requests.
// Hidden widgets stay in widgets_values so existing workflows keep their indices.
import { app } from "../../scripts/app.js";

const NODE_NAME = "TextJoinWithSource";
const COUNT_WIDGET = "拼接数量";
const MAX_SEGMENTS = 16;

app.registerExtension({
    name: "Yue2.TextJoinWithSource.UI",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData?.name !== NODE_NAME) return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function (...args) {
            const result = onNodeCreated?.apply(this, args);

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
                this.setSize?.([
                    this.size[0],
                    Math.max(this.size[1], this.computeSize()[1]),
                ]);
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
