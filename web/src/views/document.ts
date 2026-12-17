/**
 * Document workspace: resolves the view of a document from its format (format
 * routing) and hosts that view. The concrete viewers/editors arrive in T111–T117;
 * until then each view shows a placeholder with the document's details.
 */

import type { AppContext } from "../context";
import { h, saveBlob } from "../dom";
import { formatBytes, VIEW_LABELS, VIEW_TASKS, viewForFormat, type ViewName } from "../formats";
import { describeError, formatTime } from "./home";

/** Render the workspace of document `id` with `view` (null = routed by format). */
export function renderDocument(
  root: HTMLElement,
  ctx: AppContext,
  id: string,
  view: ViewName | null,
): () => void {
  let disposed = false;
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
          h(
            "div",
            { class: "view-host", attrs: { "data-testid": "view-host" } },
            h("p", {
              class: "placeholder",
              text: `「${VIEW_LABELS[view]}」介面將於 ${VIEW_TASKS[view]} 實作。`,
            }),
          ),
        ),
      );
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
  };
}
