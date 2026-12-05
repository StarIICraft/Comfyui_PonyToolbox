import { app } from "../../../scripts/app.js";


const NODE_TYPE = "PonyToolboxMatting";
const BEN3_BACKEND = "BEN3 抠图";
const INSPYRENET_BACKEND = "INSPYRENET 抠图";
const FEYNOBG_BACKEND = "FeyNoBg 抠图";
const originalWidgets = new WeakMap();


function findWidget(node, name) {
    return node?.widgets?.find(widget => widget?.name === name) || null;
}


function getLink(node, linkId) {
    const graph = node?.graph;
    return graph?.getLink?.(linkId)
        || graph?.links?.get?.(linkId)
        || (Array.isArray(graph?.links)
            ? graph.links.find(link => link?.[0] === linkId)
            : null);
}


function getInput(node, name) {
    return node?.inputs?.find(
        input => input?.name === name
            || input?.widget?.name === name
    ) || null;
}


function getUpstreamPrimitive(node, widgetName) {
    const input = getInput(node, widgetName);
    if (input?.link == null) {
        return null;
    }

    const link = getLink(node, input.link);
    if (!link) {
        return null;
    }
    const originId = Array.isArray(link) ? link[1] : link.origin_id;
    const primitive = node.graph?.getNodeById?.(originId)
        || node.graph?._nodes_by_id?.[originId]
        || node.graph?.nodes?.find(item => item.id === originId);
    return primitive?.type === "PrimitiveNode" ? primitive : null;
}


function getEffectiveWidgetValue(node, widgetName) {
    const primitive = getUpstreamPrimitive(node, widgetName);
    if (primitive?.widgets?.length) {
        return primitive.widgets[0].value;
    }
    return findWidget(node, widgetName)?.value;
}


function setPrimitiveDisplayOverride(primitive, value) {
    if (!primitive) {
        return;
    }
    const properties = primitive.properties ||= {};
    const displayOnly = value != null;
    const displayValue = value ?? null;
    const updates = {
        sdppp_display_value: displayValue,
        sdppp_display_only: displayOnly,
    };
    for (const [key, nextValue] of Object.entries(updates)) {
        if (properties[key] === nextValue) {
            continue;
        }
        if (primitive.setProperty) {
            primitive.setProperty(key, nextValue);
        } else {
            properties[key] = nextValue;
        }
    }
}


function syncPrimitiveDisplays(node) {
    const backend = getEffectiveWidgetValue(node, "backend");
    setPrimitiveDisplayOverride(
        getUpstreamPrimitive(node, "ben3_model"),
        backend === BEN3_BACKEND ? null : "***（不支持）",
    );
    setPrimitiveDisplayOverride(
        getUpstreamPrimitive(node, "ben3_image_size"),
        backend === FEYNOBG_BACKEND || backend == null
            ? "***（不支持，固定 1024）"
            : null,
    );
}


function setWidgetAvailable(node, widget, available) {
    if (!widget) {
        return;
    }

    if (!originalWidgets.has(widget)) {
        originalWidgets.set(widget, {
            type: widget.type,
            computeSize: widget.computeSize,
            label: widget.label,
        });
    }

    const original = originalWidgets.get(widget);
    widget.type = original.type;
    widget.computeSize = original.computeSize;
    widget.hidden = false;
    widget.options ||= {};
    widget.options.hidden = false;
    widget.disabled = !available;
    widget.options.disabled = !available;
    widget.label = available
        ? original.label
        : `${widget.name} ***`;

    node.setDirtyCanvas?.(true, true);
}


function updateBackendWidgets(node) {
    const backend = getEffectiveWidgetValue(node, "backend");
    const model = findWidget(node, "ben3_model");
    const imageSize = findWidget(node, "ben3_image_size");
    if (backend == null || !model || !imageSize) {
        return;
    }

    setWidgetAvailable(
        node,
        model,
        backend === BEN3_BACKEND,
    );
    setWidgetAvailable(
        node,
        imageSize,
        backend === BEN3_BACKEND
            || backend === INSPYRENET_BACKEND,
    );
}


function syncNode(node) {
    updateBackendWidgets(node);
    syncPrimitiveDisplays(node);
}


function setupNode(node) {
    if (!node || node.__ponyMattingSetupDone) {
        return;
    }

    const backend = findWidget(node, "backend");
    if (!backend) {
        return;
    }

    node.__ponyMattingSetupDone = true;
    const callback = backend.callback;
    backend.callback = function () {
        const result = callback?.apply(this, arguments);
        syncNode(node);
        return result;
    };

    syncNode(node);
}


app.registerExtension({
    name: "PonyToolbox.Matting.Ben3Model",

    setup() {
        setInterval(() => {
            for (const node of app.graph?._nodes || []) {
                if (node.type === NODE_TYPE) {
                    syncNode(node);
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
            setupNode(this);
            setTimeout(() => syncNode(this), 0);
            return result;
        };

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const result = onConfigure?.apply(this, arguments);
            setupNode(this);
            setTimeout(() => syncNode(this), 0);
            setTimeout(() => syncNode(this), 250);
            return result;
        };

        const onConnectionsChange = nodeType.prototype.onConnectionsChange;
        nodeType.prototype.onConnectionsChange = function () {
            const result =
                onConnectionsChange?.apply(this, arguments);
            setTimeout(() => syncNode(this), 0);
            setTimeout(() => syncNode(this), 250);
            return result;
        };

    },
});
