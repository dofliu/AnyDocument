/** Home view: file upload (picker and drag & drop) and the list of open documents. */

import { ApiError, type DocumentInfo } from "../api";
import type { AppContext } from "../context";
import { clear, h, saveBlob } from "../dom";
import { acceptAttribute, formatBytes, VIEW_LABELS, viewForFormat } from "../formats";

/** Describe an error for the user. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.status ? `${error.message}（${error.code}，HTTP ${error.status}）` : error.message;
  }
  return error instanceof Error ? error.message : String(error);
}

/** Format an ISO 8601 time for the list. */
export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString("zh-TW", { hour12: false });
}

/** Render the home view into `root`. Returns a cleanup function. */
export function renderHome(root: HTMLElement, ctx: AppContext): () => void {
  let disposed = false;
  const input = h("input", {
    attrs: { type: "file", multiple: "", id: "file-input", "data-testid": "file-input" },
    class: "visually-hidden",
  });
  const dropZone = h(
    "label",
    {
      class: "drop-zone",
      attrs: { for: "file-input", "data-testid": "drop-zone" },
    },
    h("strong", { text: "選擇檔案" }),
    " 或拖曳檔案到這裡上傳",
  );
  const queue = h("ul", { class: "upload-queue", attrs: { "data-testid": "upload-queue" } });
  const listStatus = h("p", { class: "muted", attrs: { "data-testid": "list-status" } });
  const tbody = h("tbody");
  const table = h(
    "table",
    { class: "doc-table", attrs: { "data-testid": "doc-table" } },
    h(
      "thead",
      {},
      h(
        "tr",
        {},
        h("th", { text: "檔名" }),
        h("th", { text: "格式" }),
        h("th", { text: "大小" }),
        h("th", { text: "上傳時間" }),
        h("th", { text: "操作" }),
      ),
    ),
    tbody,
  );
  const refreshButton = h("button", {
    text: "重新整理",
    attrs: { type: "button", "data-testid": "refresh" },
    on: { click: () => void refresh() },
  });

  root.append(
    h(
      "section",
      { class: "panel" },
      h("h2", { text: "上傳文件" }),
      input,
      dropZone,
      queue,
    ),
    h(
      "section",
      { class: "panel" },
      h("div", { class: "panel-head" }, h("h2", { text: "文件清單" }), refreshButton),
      listStatus,
      table,
    ),
  );

  // The accept list only filters the file picker; the server validates uploads.
  ctx
    .formats()
    .then((formats) => {
      if (!disposed && formats.length) input.accept = acceptAttribute(formats);
    })
    .catch(() => undefined);

  function row(doc: DocumentInfo): HTMLTableRowElement {
    const view = viewForFormat(doc.format);
    const open = h("a", {
      text: doc.filename,
      attrs: { href: ctx.href({ name: "document", id: doc.id, view: null }), "data-testid": "open-doc" },
    });
    const download = h("button", {
      text: "下載",
      attrs: { type: "button", "data-testid": "download-doc" },
      on: {
        click: () => {
          ctx.api.download(doc.id).then(
            (blob) => saveBlob(blob, doc.filename),
            (error: unknown) => ctx.notify(`下載失敗：${describeError(error)}`, "error"),
          );
        },
      },
    });
    const remove = h("button", {
      text: "刪除",
      class: "danger",
      attrs: { type: "button", "data-testid": "delete-doc" },
    });
    remove.addEventListener("click", () => {
      if (remove.dataset.confirm !== "1") {
        remove.dataset.confirm = "1";
        remove.textContent = "確認刪除";
        return;
      }
      remove.disabled = true;
      ctx.api.deleteDocument(doc.id).then(
        () => void refresh(),
        (error: unknown) => {
          remove.disabled = false;
          ctx.notify(`刪除失敗：${describeError(error)}`, "error");
        },
      );
    });
    return h(
      "tr",
      { dataset: { docId: doc.id, format: doc.format } },
      h("td", {}, open),
      h("td", {}, h("span", { class: "badge", text: doc.format.toUpperCase() }), ` ${VIEW_LABELS[view]}`),
      h("td", { text: formatBytes(doc.size) }),
      h("td", { text: formatTime(doc.created) }),
      h("td", { class: "actions" }, download, remove),
    );
  }

  async function refresh(): Promise<void> {
    listStatus.textContent = "載入中…";
    try {
      const docs = await ctx.api.listDocuments();
      if (disposed) return;
      clear(tbody);
      // Newest first is more useful in the UI; the API lists oldest first.
      for (const doc of [...docs].reverse()) tbody.append(row(doc));
      table.hidden = docs.length === 0;
      listStatus.textContent = docs.length ? `共 ${docs.length} 份文件` : "尚無文件，請先上傳。";
    } catch (error) {
      if (disposed) return;
      table.hidden = true;
      listStatus.textContent = `無法取得文件清單：${describeError(error)}`;
    }
  }

  async function uploadOne(file: File): Promise<void> {
    const progress = h("progress", { attrs: { max: "100", value: "0" } });
    const status = h("span", { class: "status", text: "上傳中…" });
    const item = h(
      "li",
      { dataset: { filename: file.name, state: "uploading" } },
      h("span", { class: "name", text: file.name }),
      progress,
      status,
    );
    queue.prepend(item);
    try {
      const doc = await ctx.api.upload(file, (loaded, total) => {
        progress.value = total ? Math.round((loaded / total) * 100) : 0;
      });
      progress.value = 100;
      item.dataset.state = "done";
      clear(status);
      status.append(
        "完成 — ",
        h("a", { text: "開啟", attrs: { href: ctx.href({ name: "document", id: doc.id, view: null }) } }),
      );
      if (doc.macros_removed.length) {
        status.append(`（已移除巨集：${doc.macros_removed.join("、")}）`);
      }
    } catch (error) {
      item.dataset.state = "error";
      progress.remove();
      status.textContent = `失敗：${describeError(error)}`;
      status.classList.add("error");
    }
  }

  async function uploadFiles(files: Iterable<File>): Promise<void> {
    const list = [...files];
    if (!list.length) return;
    // Sequential uploads keep the order predictable and respect rate limits.
    for (const file of list) {
      if (disposed) return;
      await uploadOne(file);
    }
    if (!disposed) await refresh();
  }

  input.addEventListener("change", () => {
    const files = input.files ? [...input.files] : [];
    input.value = "";
    void uploadFiles(files);
  });
  const stop = (event: Event): void => {
    event.preventDefault();
    event.stopPropagation();
  };
  dropZone.addEventListener("dragenter", (event) => {
    stop(event);
    dropZone.classList.add("dragging");
  });
  dropZone.addEventListener("dragover", stop);
  dropZone.addEventListener("dragleave", (event) => {
    stop(event);
    dropZone.classList.remove("dragging");
  });
  dropZone.addEventListener("drop", (event) => {
    stop(event);
    dropZone.classList.remove("dragging");
    const files = (event as DragEvent).dataTransfer?.files;
    if (files) void uploadFiles(files);
  });

  void refresh();
  return () => {
    disposed = true;
  };
}
