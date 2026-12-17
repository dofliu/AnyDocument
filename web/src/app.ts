/** Application shell: header, notifications, routing to views. */

import { ApiClient, ApiError, type FormatInfo } from "./api";
import { ApiKeyStore } from "./config";
import type { AppContext, NoticeKind } from "./context";
import { clear, h } from "./dom";
import { routeHref, Router, type Route } from "./router";
import { renderDocument } from "./views/document";
import { describeError, renderHome } from "./views/home";

/** Options of {@link mountApp}. */
export interface AppOptions {
  apiBase: string;
  keys?: ApiKeyStore;
  fetch?: typeof fetch;
}

/** The mounted application (returned for tests). */
export interface MountedApp {
  context: AppContext;
  router: Router;
  /** Re-render the current route. */
  render(): void;
  /** Stop routing and empty the root element. */
  destroy(): void;
}

/** Build the shell inside `root` and start routing. */
export function mountApp(root: HTMLElement, options: AppOptions): MountedApp {
  const keys = options.keys ?? new ApiKeyStore();
  const api = new ApiClient({
    baseUrl: options.apiBase,
    apiKey: () => keys.get(),
    ...(options.fetch ? { fetch: options.fetch } : {}),
  });

  const serverStatus = h("span", { class: "server-status", text: "連線中…", attrs: { "data-testid": "server-status" } });
  const keyInput = h("input", {
    attrs: { type: "password", placeholder: "API 金鑰", autocomplete: "off", "data-testid": "api-key-input" },
  });
  const keyForm = h(
    "form",
    { class: "key-form", attrs: { "data-testid": "api-key-form" } },
    keyInput,
    h("button", { text: "套用", attrs: { type: "submit" } }),
  );
  keyForm.hidden = true;
  const notice = h("div", { class: "notice", attrs: { role: "status", "data-testid": "notice" } });
  notice.hidden = true;
  const main = h("main", { attrs: { "data-testid": "main" } });

  root.append(
    h(
      "header",
      { class: "app-header" },
      h("a", { class: "brand", text: "AnyDocument", attrs: { href: "#/" } }),
      h("div", { class: "header-right" }, keyForm, serverStatus),
    ),
    notice,
    main,
  );

  let formatsPromise: Promise<FormatInfo[]> | null = null;
  let cleanup: (() => void) | null = null;
  let noticeTimer: ReturnType<typeof setTimeout> | undefined;

  const context: AppContext = {
    api,
    formats() {
      formatsPromise ??= api.formats().catch((error: unknown) => {
        formatsPromise = null;
        throw error;
      });
      return formatsPromise;
    },
    navigate(route: Route, replace = false) {
      router.navigate(route, replace);
    },
    href: routeHref,
    notify(message: string, kind: NoticeKind = "info") {
      notice.textContent = message;
      notice.dataset.kind = kind;
      notice.hidden = false;
      clearTimeout(noticeTimer);
      noticeTimer = setTimeout(() => {
        notice.hidden = true;
      }, 6000);
    },
  };

  function show(route: Route): void {
    cleanup?.();
    cleanup = null;
    clear(main);
    main.dataset.route = route.name;
    switch (route.name) {
      case "home":
        cleanup = renderHome(main, context);
        break;
      case "document":
        cleanup = renderDocument(main, context, route.id, route.view);
        break;
      case "not-found":
        main.append(
          h("section", { class: "panel" }, h("h2", { text: "找不到頁面" }), h("p", {}, h("a", { text: "回到文件清單", attrs: { href: "#/" } }))),
        );
        break;
    }
  }

  const router = new Router(show);

  function checkServer(): void {
    api.health().then(
      (health) => {
        serverStatus.textContent = `伺服器 v${health.version}`;
        serverStatus.dataset.state = "ok";
        keyForm.hidden = !health.auth_required;
      },
      (error: unknown) => {
        serverStatus.dataset.state = "error";
        if (error instanceof ApiError && error.status === 401) {
          serverStatus.textContent = "需要 API 金鑰";
          keyForm.hidden = false;
        } else {
          serverStatus.textContent = `無法連線伺服器：${describeError(error)}`;
        }
      },
    );
  }

  keyForm.addEventListener("submit", (event) => {
    event.preventDefault();
    keys.set(keyInput.value);
    keyInput.value = "";
    formatsPromise = null;
    checkServer();
    show(router.current());
  });

  checkServer();
  router.start();

  return {
    context,
    router,
    render: () => show(router.current()),
    destroy() {
      cleanup?.();
      router.stop();
      clearTimeout(noticeTimer);
      clear(root);
    },
  };
}
