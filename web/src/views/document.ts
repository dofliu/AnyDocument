/**
 * Document workspace: resolves the view of a document from its format (format
 * routing) and hosts that view. The generic viewer (T111) serves the `viewer`,
 * `image` and `text` views, the PDF page editor (T112) the `pdf` view and the
 * spreadsheet view (T113) the `spreadsheet` view; the editors of T114–T117 show a
 * placeholder until they are implemented.
 */

import type { AppContext } from "../context";
import { h, saveBlob } from "../dom";
import { formatBytes, VIEW_LABELS, VIEW_TASKS, viewForFormat, type ViewName } from "../formats";
import { describeError, formatTime } from "./home";
import { renderPdfEditor } from "./pdf-editor";
import { renderSpreadsheet } from "./spreadsheet";
import { renderViewer } from "./viewer";

/** Views served by the generic paged viewer (T111). */
const VIEWER_VIEWS: ReadonlySet<ViewName> = new Set<ViewName>(["viewer", "image", "text"]);

/** Formats the spreadsheet view (T113) can open (`/sheets`, `/cells`). */
const SPREADSHEET_FORMATS: ReadonlySet<string> = new Set(["xlsx", "xls", "ods", "csv", "tsv"]);

/** Render the workspace of document `id` with `view` (null = routed by format). */
export function renderDocument(
  root: HTMLElement,
  ctx: AppContext,
  id: string,
  view: ViewName | null,
): () => void {
  let disposed = false;
  let disposeView: (() => void) | null = null;
  const status = h("p", { class: "muted", text: "載入中…", attrs: { "data-testid": "doc-status" } });
  root.append(status);

  ctx.api.getDocument(id).then(
    (doc) => {
      if (disposed) return;
      const routed = viewForFormat(doc.format);
      if (view === null) {
        ctx.navigate({ name: "document", id, view: routed }, true);
        return;
      }
      status.remove();
      const views: ViewName[] = routed === "viewer" ? ["viewer"] : [routed, "viewer"];
      if (!views.includes(view)) views.push(view);
      const tabs = h(
        "nav",
        { class: "view-tabs", attrs: { "aria-label": "檢視模式" } },
        ...views.map((name) =>
          h("a", {
            text: VIEW_LABELS[name],
            class: name === view ? "active" : "",
            attrs: {
              href: ctx.href({ name: "document", id, view: name }),
              "data-testid": `view-tab-${name}`,
              ...(name === view ? { "aria-current": "page" } : {}),
            },
          }),
        ),
      );
      const download = h("button", {
        text: "下載",
        attrs: { type: "button", "data-testid": "download" },
        on: {
          click: () => {
            ctx.api.download(doc.id).then(
              (blob) => saveBlob(blob, doc.filename),
              (error: unknown) => ctx.notify(`下載失敗：${describeError(error)}`, "error"),
            );
          },
        },
      });
      const viewHost = h("div", { class: "view-host", attrs: { "data-testid": "view-host" } });
      root.append(
        h(
          "section",
          { class: "panel", attrs: { "data-testid": "workspace", "data-view": view, "data-format": doc.format } },
          h(
            "div",
            { class: "panel-head" },
            h("h2", { text: doc.filename, attrs: { "data-testid": "doc-title" } }),
            download,
          ),
          h(
            "dl",
            { class: "doc-meta" },
            h("dt", { text: "格式" }),
            h("dd", { text: doc.format.toUpperCase(), attrs: { "data-testid": "doc-format" } }),
            h("dt", { text: "大小" }),
            h("dd", { text: formatBytes(doc.size) }),
            h("dt", { text: "上傳時間" }),
            h("dd", { text: formatTime(doc.created) }),
            h("dt", { text: "到期時間" }),
            h("dd", { text: formatTime(doc.expires) }),
          ),
          tabs,
          viewHost,
        ),
      );
      if (view === "pdf" && doc.format === "pdf") {
        disposeView = renderPdfEditor(viewHost, ctx, doc);
      } else if (view === "spreadsheet" && SPREADSHEET_FORMATS.has(doc.format)) {
        disposeView = renderSpreadsheet(viewHost, ctx, doc);
      } else if (VIEWER_VIEWS.has(view)) {
        disposeView = renderViewer(viewHost, ctx, doc, { textFirst: view === "text" });
      } else {
        viewHost.append(
          h("p", {
            class: "placeholder",
            text: `「${VIEW_LABELS[view]}」介面將於 ${VIEW_TASKS[view]} 實作；可先使用「${VIEW_LABELS.viewer}」分頁瀏覽。`,
          }),
        );
      }
    },
    (error: unknown) => {
      if (disposed) return;
      status.textContent = `無法開啟文件：${describeError(error)}`;
      status.classList.add("error");
      root.append(h("p", {}, h("a", { text: "回到文件清單", attrs: { href: ctx.href({ name: "home" }) } })));
    },
  );

  return () => {
    disposed = true;
    disposeView?.();
  };
}
