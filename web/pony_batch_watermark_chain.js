import { app } from "../../../scripts/app.js";


const NODE_TYPE = "PonyBatchWatermark";
const LOCKED_WHEN_CHAINED = [
    "input_mode",
    "resize_mode",
    "target_width",
    "target_height",
    "megapixels",
    "crop_mode",
    "canvas_color",
    "interpolation",
    "output_quality",
];
const SECTION_HEADERS = [
    { name: "__pony_watermark_section_main", title: "主要切换", before: "input_mode" },
    { name: "__pony_watermark_section_shared", title: "共用设置", before: "seed" },
    { name: "__pony_watermark_section_single", title: "单贴图模式", before: "single_position" },
    { name: "__pony_watermark_section_array", title: "阵列贴图模式", before: "array_pattern" },
];
const originalWidgets = new WeakMap();


function findWidget(node, name) {
    return node?.widgets?.find(widget => widget?.name === name) || null;
}


function hasChainInput(node) {
    const input = node?.inputs?.find(item => item?.name === "chain_input");
    return input?.link != null;
}


function setWidgetLocked(node, widget, locked) {
    if (!widget) {
        return;
    }
    if (!originalWidgets.has(widget)) {
        originalWidgets.set(widget, { label: widget.label });
    }
    const original = originalWidgets.get(widget);
    widget.disabled = locked;
    widget.options ||= {};
    widget.options.disabled = locked;
    widget.label = locked ? `${original.label}（继承上游）` : original.label;
    node.setDirtyCanvas?.(true, true);
}


function syncChainLocks(node) {
    const chained = hasChainInput(node);
    for (const name of LOCKED_WHEN_CHAINED) {
        setWidgetLocked(node, findWidget(node, name), chained);
    }
}


function createSectionHeader(name, title) {
    return {
        name,
        type: "pony-section-header",
        value: "",
        serialize: false,
        options: { serialize: false },
        __ponySectionHeader: true,
        computeSize(width) {
            return [width || 240, 32];
        },
        draw(ctx, node, width, y, height) {
            const margin = 12;
            const top = y + 3;
            const barHeight = Math.max(22, height - 6);
            ctx.save();
            ctx.fillStyle = "rgba(70, 100, 140, 0.48)";
            ctx.strokeStyle = "rgba(155, 185, 220, 0.55)";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.roundRect?.(margin, top, width - margin * 2, barHeight, 5);
            if (ctx.roundRect) {
                ctx.fill();
                ctx.stroke();
            } else {
                ctx.fillRect(margin, top, width - margin * 2, barHeight);
                ctx.strokeRect(margin, top, width - margin * 2, barHeight);
            }
            ctx.fillStyle = "#f1f5f9";
            ctx.font = "bold 12px Arial, sans-serif";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(title, width / 2, top + barHeight / 2);
            ctx.restore();
        },
    };
}


function installSectionHeaders(node) {
    if (!Array.isArray(node?.widgets)) {
        return;
    }
    for (let index = node.widgets.length - 1; index >= 0; index -= 1) {
        if (node.widgets[index]?.__ponySectionHeader) {
            node.widgets.splice(index, 1);
        }
    }
    for (const section of SECTION_HEADERS) {
        const firstWidget = findWidget(node, section.before);
        const index = firstWidget
            ? node.widgets.indexOf(firstWidget)
            : node.widgets.length;
        node.widgets.splice(
            index === -1 ? node.widgets.length : index,
            0,
            createSectionHeader(section.name, section.title),
        );
    }
    const computed = node.computeSize?.();
    if (Array.isArray(computed)) {
        node.setSize?.([
            Math.max(node.size?.[0] || 0, computed[0]),
            Math.max(node.size?.[1] || 0, computed[1]),
        ]);
    }
    node.setDirtyCanvas?.(true, true);
}


app.registerExtension({
    name: "PonyToolbox.BatchWatermark.Layout",

    setup() {
        setInterval(() => {
            for (const node of app.graph?._nodes || []) {
                if (node.type === NODE_TYPE) {
                    syncChainLocks(node);
                }
            }
        }, 500);
    },

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData?.name !== NODE_TYPE) {
            return;
        }

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = onNodeCreated?.apply(this, arguments);
            setTimeout(() => {
                installSectionHeaders(this);
                syncChainLocks(this);
            }, 0);
            return result;
        };

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const result = onConfigure?.apply(this, arguments);
            setTimeout(() => {
                installSectionHeaders(this);
                syncChainLocks(this);
            }, 0);
            setTimeout(() => {
                installSectionHeaders(this);
                syncChainLocks(this);
            }, 250);
            return result;
        };

        const onConnectionsChange = nodeType.prototype.onConnectionsChange;
        nodeType.prototype.onConnectionsChange = function () {
            const result = onConnectionsChange?.apply(this, arguments);
            setTimeout(() => syncChainLocks(this), 0);
            setTimeout(() => syncChainLocks(this), 250);
            return result;
        };
    },
});
