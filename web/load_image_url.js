import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_NAME = "LoadImageURL";

function parseTimestampMs(ts) {
    if (typeof ts !== "string" || !ts) {
        return 0;
    }
    const ms = Date.parse(ts);
    return Number.isNaN(ms) ? 0 : ms;
}

function sortEntriesByTimestamp(entries) {
    if (!Array.isArray(entries)) {
        return [];
    }
    return entries
        .map((entry, idx) => ({ entry, idx }))
        .filter(({ entry }) => entry && typeof entry.url === "string" && entry.url.trim().length > 0)
        .sort((a, b) => {
            const diff = parseTimestampMs(a.entry.timestamp) - parseTimestampMs(b.entry.timestamp);
            if (diff !== 0) {
                return diff;
            }
            const tsA = typeof a.entry.timestamp === "string" ? a.entry.timestamp : "";
            const tsB = typeof b.entry.timestamp === "string" ? b.entry.timestamp : "";
            if (tsA !== tsB) {
                return tsA < tsB ? -1 : 1;
            }
            return a.idx - b.idx;
        })
        .map(({ entry }) => entry);
}

function getUrlWidget(node) {
    return node.widgets?.find((w) => w.name === "image_url") || null;
}

function loadNodePreview(node, url) {
    const token = (node._urlPreviewToken || 0) + 1;
    node._urlPreviewToken = token;

    const cleaned = typeof url === "string" ? url.trim() : "";
    if (!cleaned) {
        node.imgs = undefined;
        node.graph?.setDirtyCanvas(true, true);
        return;
    }

    node.previewMediaType = "image";

    const applyImage = (img) => {
        if (node._urlPreviewToken !== token) {
            return;
        }
        node.imageIndex = null;
        node.imgs = [img];
        node.setSizeForImage?.();
        node.graph?.setDirtyCanvas(true, true);
        app.graph?.setDirtyCanvas(true, true);
    };

    const loadViaProxy = () => {
        if (node._urlPreviewToken !== token) {
            return;
        }
        const proxyImg = new Image();
        proxyImg.onload = () => applyImage(proxyImg);
        proxyImg.onerror = () => {
            if (node._urlPreviewToken !== token) {
                return;
            }
            node.imgs = undefined;
            node.graph?.setDirtyCanvas(true, true);
            app.graph?.setDirtyCanvas(true, true);
        };
        proxyImg.src = api.apiURL(`/load_image_url/preview?url=${encodeURIComponent(cleaned)}`);
    };

    const directImg = new Image();
    directImg.referrerPolicy = "no-referrer";
    directImg.onload = () => applyImage(directImg);
    directImg.onerror = () => loadViaProxy();
    directImg.src = cleaned;
}

function syncNodeOptions(node, entries, { preserveSelection = true } = {}) {
    const urlWidget = getUrlWidget(node);
    if (!urlWidget) {
        return;
    }

    const ordered = sortEntriesByTimestamp(entries);
    const urls = ordered.map((e) => e.url);

    const currentValue = typeof urlWidget.value === "string" ? urlWidget.value.trim() : "";
    if (preserveSelection && currentValue && !urls.includes(currentValue)) {
        urls.push(currentValue);
    }

    urlWidget.options = urlWidget.options || {};
    urlWidget.options.values = urls;

    if (!currentValue && urls.length > 0) {
        urlWidget.value = urls[0];
    }
}

function syncAllNodes(entries) {
    const nodes = app.graph?._nodes || [];
    for (const node of nodes) {
        if (node.comfyClass === NODE_NAME) {
            syncNodeOptions(node, entries, { preserveSelection: true });
        }
    }
}

async function fetchStoredEntries() {
    const resp = await api.fetchApi("/load_image_url/list");
    if (!resp.ok) {
        throw new Error(`Failed to fetch URL list (${resp.status})`);
    }
    const data = await resp.json();
    return Array.isArray(data.entries) ? data.entries : [];
}

async function addStoredUrl(url) {
    const resp = await api.fetchApi("/load_image_url/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.error || `Failed to save URL (${resp.status})`);
    }
    return data;
}

function openAddUrlDialog(onSubmit, initialValue = "") {
    const overlay = document.createElement("div");
    Object.assign(overlay.style, {
        position: "fixed",
        inset: "0",
        background: "rgba(0, 0, 0, 0.55)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: "10000",
    });

    const dialog = document.createElement("div");
    Object.assign(dialog.style, {
        background: "var(--comfy-menu-bg, #202020)",
        color: "var(--input-text, #f0f0f0)",
        border: "1px solid var(--border-color, #444)",
        borderRadius: "8px",
        padding: "16px",
        width: "min(520px, 90vw)",
        boxShadow: "0 12px 32px rgba(0, 0, 0, 0.45)",
        fontFamily: "sans-serif",
    });

    const title = document.createElement("div");
    title.textContent = "Add Image URL";
    Object.assign(title.style, {
        fontSize: "15px",
        fontWeight: "600",
        marginBottom: "10px",
    });

    const input = document.createElement("input");
    input.type = "url";
    input.placeholder = "https://example.org/example.jpg";
    input.value = initialValue;
    Object.assign(input.style, {
        width: "100%",
        boxSizing: "border-box",
        padding: "8px 10px",
        borderRadius: "4px",
        border: "1px solid var(--border-color, #555)",
        background: "var(--comfy-input-bg, #151515)",
        color: "var(--input-text, #f0f0f0)",
        fontSize: "13px",
        outline: "none",
    });

    const errorEl = document.createElement("div");
    Object.assign(errorEl.style, {
        color: "#ff6b6b",
        fontSize: "12px",
        marginTop: "6px",
        minHeight: "16px",
    });

    const actions = document.createElement("div");
    Object.assign(actions.style, {
        display: "flex",
        justifyContent: "flex-end",
        gap: "8px",
        marginTop: "12px",
    });

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.textContent = "Cancel";
    Object.assign(cancelBtn.style, {
        padding: "6px 14px",
        borderRadius: "4px",
        border: "1px solid var(--border-color, #555)",
        background: "transparent",
        color: "var(--input-text, #f0f0f0)",
        cursor: "pointer",
    });

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.textContent = "Add";
    Object.assign(addBtn.style, {
        padding: "6px 14px",
        borderRadius: "4px",
        border: "none",
        background: "#3b82f6",
        color: "#ffffff",
        fontWeight: "600",
        cursor: "pointer",
    });

    const close = () => {
        document.removeEventListener("keydown", onKeyDown, true);
        overlay.remove();
    };

    const submit = async () => {
        const raw = input.value.trim();
        if (!raw) {
            errorEl.textContent = "Please enter an http:// or https:// image URL.";
            return;
        }
        addBtn.disabled = true;
        errorEl.textContent = "";
        try {
            await onSubmit(raw);
            close();
        } catch (err) {
            errorEl.textContent = err?.message || "Failed to add URL.";
            addBtn.disabled = false;
            input.focus();
        }
    };

    const onKeyDown = (e) => {
        if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            close();
        }
    };

    input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            e.stopPropagation();
            submit();
        }
    });

    cancelBtn.addEventListener("click", close);
    addBtn.addEventListener("click", submit);
    overlay.addEventListener("click", (e) => {
        if (e.target === overlay) {
            close();
        }
    });
    document.addEventListener("keydown", onKeyDown, true);

    actions.append(cancelBtn, addBtn);
    dialog.append(title, input, errorEl, actions);
    overlay.append(dialog);
    document.body.append(overlay);

    requestAnimationFrame(() => {
        input.focus();
        input.select();
    });
}

app.registerExtension({
    name: "Comfy.LoadImageURL",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_NAME) {
            return;
        }

        const origOnNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = origOnNodeCreated?.apply(this, arguments);
            const node = this;
            const urlWidget = getUrlWidget(node);

            if (urlWidget) {
                const origCallback = urlWidget.callback;
                urlWidget.callback = function (value) {
                    const cbResult = origCallback?.apply(this, arguments);
                    loadNodePreview(node, value);
                    return cbResult;
                };
            }

            const addWidget = node.addWidget("button", "add image url", null, () => {
                openAddUrlDialog(async (url) => {
                    const data = await addStoredUrl(url);
                    syncAllNodes(data.entries);
                    const targetWidget = getUrlWidget(node);
                    if (targetWidget) {
                        targetWidget.value = data.entry.url;
                        targetWidget.callback?.(data.entry.url);
                    } else {
                        loadNodePreview(node, data.entry.url);
                    }
                });
            });
            addWidget.serialize = false;

            fetchStoredEntries()
                .then((entries) => {
                    syncNodeOptions(node, entries, { preserveSelection: true });
                    const activeWidget = getUrlWidget(node);
                    if (activeWidget?.value) {
                        loadNodePreview(node, activeWidget.value);
                    }
                })
                .catch(() => {
                    const activeWidget = getUrlWidget(node);
                    if (activeWidget?.value) {
                        loadNodePreview(node, activeWidget.value);
                    }
                });

            return result;
        };

        const origOnConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const result = origOnConfigure?.apply(this, arguments);
            const node = this;
            const urlWidget = getUrlWidget(node);
            const savedValue = urlWidget?.value || "";

            if (savedValue) {
                loadNodePreview(node, savedValue);
            }

            fetchStoredEntries()
                .then((entries) => {
                    syncNodeOptions(node, entries, { preserveSelection: true });
                    if (urlWidget && savedValue) {
                        urlWidget.value = savedValue;
                    }
                })
                .catch(() => {});

            return result;
        };
    },
});
