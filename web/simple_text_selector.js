import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";


const EXTENSION_NAME =
    "PonyToolbox.SimpleTextSelector";

const NODE_TYPES = new Set([
    "PonyToolboxSimpleTextSelector",
]);

const ROUTE_PREFIX =
    "/editable_text_selector";

function noPresetTitleLabel() {
    const locale = String(
        app?.ui?.settings?.getSettingValue?.("Comfy.Locale")
        || "en"
    ).toLowerCase();
    return locale.startsWith("zh")
        ? "无预设标题"
        : "No preset titles";
}

const SELECTION_PROPERTY =
    "simpleTextSelectorSelection";


function findWidget(node, name) {
    if (!node || !Array.isArray(node.widgets)) {
        return null;
    }

    return (
        node.widgets.find(
            widget => widget && widget.name === name
        ) || null
    );
}


function getWidgetValue(widget) {
    if (!widget) {
        return "";
    }

    if (
        widget.value === undefined ||
        widget.value === null
    ) {
        return "";
    }

    return String(widget.value);
}


function safeArray(value) {
    return Array.isArray(value) ? value : [];
}


function isObject(value) {
    return (
        value !== null &&
        typeof value === "object" &&
        !Array.isArray(value)
    );
}


function getSavedSelection(node) {
    if (!node || !isObject(node.properties)) {
        return {
            file: "",
            title: ""
        };
    }

    const selection =
        node.properties[SELECTION_PROPERTY];

    if (!isObject(selection)) {
        return {
            file: "",
            title: ""
        };
    }

    return {
        file:
            typeof selection.file === "string"
                ? selection.file
                : "",

        title:
            typeof selection.title === "string"
                ? selection.title
                : ""
    };
}


function saveSelection(node, file, title) {
    if (!node) {
        return;
    }

    if (!isObject(node.properties)) {
        node.properties = {};
    }

    const oldSelection =
        getSavedSelection(node);

    const newSelection = {
        file:
            typeof file === "string"
                ? file
                : "",

        title:
            typeof title === "string"
                ? title
                : ""
    };

    node.properties[SELECTION_PROPERTY] =
        newSelection;

    if (
        oldSelection.file !== newSelection.file ||
        oldSelection.title !== newSelection.title
    ) {
        try {
            if (
                node.graph &&
                typeof node.graph.change === "function"
            ) {
                node.graph.change();
            }
        } catch (error) {
            console.warn(
                "通知工作流变化失败：",
                error
            );
        }
    }
}


function setComboValues(widget, values, preferredValue = "") {
    if (!widget) {
        return "";
    }

    values = safeArray(values).filter(
        value => typeof value === "string"
    );

    if (values.length === 0) {
        values = [noPresetTitleLabel()];
    }

    if (!isObject(widget.options)) {
        widget.options = {};
    }

    widget.options.values = values;

    const currentValue =
        getWidgetValue(widget);

    let selectedValue = "";

    if (
        preferredValue &&
        values.includes(preferredValue)
    ) {
        selectedValue = preferredValue;
    } else if (
        values.includes(currentValue)
    ) {
        selectedValue = currentValue;
    } else {
        selectedValue = values[0];
    }

    widget.value = selectedValue;

    return selectedValue;
}


/*
 * Primitive 会读取节点的静态 Schema。
 * “预设标题”的静态 Schema 包含全部 TXT 的标题，
 * 因此需要把当前 TXT 的标题列表同步到已连接的 Primitive。
 */
function getGraphLink(graph, linkId) {
    if (!graph || linkId === undefined || linkId === null) {
        return null;
    }

    return (
        graph.getLink?.(linkId) ||
        graph.links?.get?.(linkId) ||
        graph.links?.[linkId] ||
        null
    );
}


function syncConnectedPrimitiveOptions(node, widgetName) {
    if (!node || !node.graph) {
        return;
    }

    const widget = findWidget(node, widgetName);
    const values = safeArray(widget?.options?.values)
        .filter(value => typeof value === "string");

    if (values.length === 0) {
        return;
    }

    const slot = safeArray(node.inputs).findIndex(
        input => input?.widget?.name === widgetName
    );

    if (slot < 0) {
        return;
    }

    const link = getGraphLink(node.graph, node.inputs[slot]?.link);
    if (!link) {
        return;
    }

    const originId =
        link.origin_id ?? link.originId;

    const primitive = node.graph.getNodeById?.(originId);
    const primitiveWidget = primitive?.widgets?.[0];

    if (
        primitive?.type !== "PrimitiveNode" ||
        !primitiveWidget
    ) {
        return;
    }

    if (!isObject(primitiveWidget.options)) {
        primitiveWidget.options = {};
    }

    primitiveWidget.options.values = [...values];

    const currentValue = getWidgetValue(primitiveWidget);
    if (!values.includes(currentValue)) {
        const sourceValue = getWidgetValue(widget);
        primitiveWidget.value = values.includes(sourceValue)
            ? sourceValue
            : values[0];
    }

    redrawNode(primitive);
}


function scheduleConnectedPrimitiveSync(node, delay = 0) {
    if (!node) {
        return;
    }

    if (node.__simplePrimitiveSyncTimer) {
        clearTimeout(node.__simplePrimitiveSyncTimer);
    }

    node.__simplePrimitiveSyncTimer = setTimeout(
        function () {
            node.__simplePrimitiveSyncTimer = null;
            syncConnectedPrimitiveOptions(node, "预设标题");
        },
        delay
    );
}


async function requestJson(url) {
    const response =
        await api.fetchApi(url);

    if (!response.ok) {
        throw new Error(
            `${response.status} ${response.statusText}`
        );
    }

    return await response.json();
}


async function getFiles() {
    const data =
        await requestJson(
            `${ROUTE_PREFIX}/files`
        );

    return safeArray(data.files);
}


async function getTitles(file) {
    const url =
        `${ROUTE_PREFIX}/titles` +
        `?file=${encodeURIComponent(file)}`;

    const data =
        await requestJson(url);

    return safeArray(data.titles);
}


function redrawNode(node) {
    if (
        node &&
        typeof node.setDirtyCanvas === "function"
    ) {
        node.setDirtyCanvas(true, true);
    }
}


function beginRequest(node) {
    node.__simpleSelectorRequestId =
        Number(node.__simpleSelectorRequestId || 0) + 1;

    return node.__simpleSelectorRequestId;
}


function isCurrentRequest(node, requestId) {
    return (
        node &&
        Number(node.__simpleSelectorRequestId || 0) ===
            requestId
    );
}


async function refreshNode(node) {
    if (!node) {
        return;
    }

    const fileWidget =
        findWidget(node, "TXT文件");

    const titleWidget =
        findWidget(node, "预设标题");

    if (!fileWidget || !titleWidget) {
        return;
    }

    const requestId =
        beginRequest(node);

    try {
        const files =
            await getFiles();

        if (!isCurrentRequest(node, requestId)) {
            return;
        }

        const savedSelection =
            getSavedSelection(node);

        const selectedFile =
            setComboValues(
                fileWidget,
                files,
                savedSelection.file ||
                getWidgetValue(fileWidget)
            );

        const titles =
            await getTitles(selectedFile);

        if (!isCurrentRequest(node, requestId)) {
            return;
        }

        const selectedTitle =
            setComboValues(
                titleWidget,
                titles,
                selectedFile === savedSelection.file
                    ? savedSelection.title
                    : getWidgetValue(titleWidget)
            );

        saveSelection(
            node,
            selectedFile,
            selectedTitle
        );

        syncConnectedPrimitiveOptions(
            node,
            "预设标题"
        );
        scheduleConnectedPrimitiveSync(
            node,
            50
        );

        redrawNode(node);

    } catch (error) {
        console.error(
            "刷新简易文本预设选择器失败：",
            error
        );
    }
}


async function onFileChanged(node) {
    if (!node) {
        return;
    }

    const fileWidget =
        findWidget(node, "TXT文件");

    const titleWidget =
        findWidget(node, "预设标题");

    if (!fileWidget || !titleWidget) {
        return;
    }

    const requestId =
        beginRequest(node);

    const file =
        getWidgetValue(fileWidget);

    try {
        const titles =
            await getTitles(file);

        if (!isCurrentRequest(node, requestId)) {
            return;
        }

        const title =
            setComboValues(
                titleWidget,
                titles
            );

        saveSelection(
            node,
            file,
            title
        );

        syncConnectedPrimitiveOptions(
            node,
            "预设标题"
        );
        scheduleConnectedPrimitiveSync(
            node,
            50
        );

        redrawNode(node);

    } catch (error) {
        console.error(
            "读取 TXT 文件标题失败：",
            error
        );
    }
}


function onTitleChanged(node) {
    const fileWidget =
        findWidget(node, "TXT文件");

    const titleWidget =
        findWidget(node, "预设标题");

    if (!fileWidget || !titleWidget) {
        return;
    }

    saveSelection(
        node,
        getWidgetValue(fileWidget),
        getWidgetValue(titleWidget)
    );
}


function wrapWidgetCallback(widget, callback) {
    if (!widget || widget.__simpleSelectorWrapped) {
        return;
    }

    widget.__simpleSelectorWrapped = true;

    const oldCallback =
        widget.callback;

    widget.callback = async function (...args) {
        if (typeof oldCallback === "function") {
            oldCallback.apply(this, args);
        }

        await callback(...args);
    };
}


function setupNode(node) {
    if (!node || node.__simpleSelectorSetupDone) {
        return;
    }

    node.__simpleSelectorSetupDone = true;

    const fileWidget =
        findWidget(node, "TXT文件");

    const titleWidget =
        findWidget(node, "预设标题");

    wrapWidgetCallback(
        fileWidget,
        async function () {
            await onFileChanged(node);
        }
    );

    wrapWidgetCallback(
        titleWidget,
        async function () {
            onTitleChanged(node);
        }
    );

    setTimeout(
        function () {
            refreshNode(node);
        },
        150
    );

    scheduleConnectedPrimitiveSync(
        node,
        0
    );
}


app.registerExtension({
    name: EXTENSION_NAME,

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (
            !nodeData ||
            !NODE_TYPES.has(nodeData.name)
        ) {
            return;
        }

        const oldOnNodeCreated =
            nodeType.prototype.onNodeCreated;

        nodeType.prototype.onNodeCreated =
            function () {
                const result =
                    oldOnNodeCreated
                        ? oldOnNodeCreated.apply(
                            this,
                            arguments
                        )
                        : undefined;

                setupNode(this);

                return result;
            };

        const oldOnConfigure =
            nodeType.prototype.onConfigure;

        nodeType.prototype.onConfigure =
            function () {
                const result =
                    oldOnConfigure
                        ? oldOnConfigure.apply(
                            this,
                            arguments
                        )
                        : undefined;

                setupNode(this);

                setTimeout(
                    () => refreshNode(this),
                    250
                );

                return result;
            };

        const oldOnConnectionsChange =
            nodeType.prototype.onConnectionsChange;

        nodeType.prototype.onConnectionsChange =
            function () {
                const result =
                    oldOnConnectionsChange
                        ? oldOnConnectionsChange.apply(
                            this,
                            arguments
                        )
                        : undefined;

                /*
                 * Primitive 连接到“预设标题”后，
                 * 等 ComfyUI 创建完 Primitive 控件再同步标题列表。
                 */
                scheduleConnectedPrimitiveSync(
                    this,
                    50
                );

                return result;
            };
    }
});
