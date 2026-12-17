/**
 * Hash-based router (`#/`, `#/docs/<id>`, `#/docs/<id>/<view>`).
 *
 * Hash routing needs no server-side rewrite rules, so the built front end can
 * be served as static files from any web server or the Docker image (T095).
 */

import { isViewName, type ViewName } from "./formats";

/** A parsed location. */
export type Route =
  | { name: "home" }
  | { name: "document"; id: string; view: ViewName | null }
  | { name: "not-found"; path: string };

const ID_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;

/** Parse a location hash (with or without the leading `#`). */
export function parseRoute(hash: string): Route {
  let path = hash.startsWith("#") ? hash.slice(1) : hash;
  const query = path.indexOf("?");
  if (query >= 0) path = path.slice(0, query);
  if (path === "" || path === "/") return { name: "home" };
  const segments = path.replace(/^\/+/, "").replace(/\/+$/, "").split("/");
  if (segments[0] === "docs" && segments.length >= 2 && segments.length <= 3) {
    let id: string;
    try {
      id = decodeURIComponent(segments[1] ?? "");
    } catch {
      return { name: "not-found", path };
    }
    if (!ID_PATTERN.test(id)) return { name: "not-found", path };
    if (segments.length === 2) return { name: "document", id, view: null };
    const view = segments[2] ?? "";
    if (isViewName(view)) return { name: "document", id, view };
  }
  return { name: "not-found", path };
}

/** Build the hash of a route. */
export function routeHref(route: Route): string {
  switch (route.name) {
    case "home":
      return "#/";
    case "document": {
      const base = `#/docs/${encodeURIComponent(route.id)}`;
      return route.view ? `${base}/${route.view}` : base;
    }
    case "not-found":
      return `#${route.path}`;
  }
}

/** Listener called with every new route. */
export type RouteListener = (route: Route) => void;

/** Watches `window.location.hash` and reports parsed routes. */
export class Router {
  private readonly listener: RouteListener;
  private readonly onHashChange = (): void => {
    this.listener(this.current());
  };

  constructor(listener: RouteListener) {
    this.listener = listener;
  }

  /** The route of the current location. */
  current(): Route {
    return parseRoute(window.location.hash);
  }

  /** Start listening and report the current route. */
  start(): void {
    window.addEventListener("hashchange", this.onHashChange);
    this.onHashChange();
  }

  /** Stop listening. */
  stop(): void {
    window.removeEventListener("hashchange", this.onHashChange);
  }

  /** Navigate to a route (adds a history entry unless `replace`). */
  navigate(route: Route, replace = false): void {
    const href = routeHref(route);
    if (replace) {
      const url = new URL(window.location.href);
      url.hash = href;
      window.history.replaceState(null, "", url);
      this.onHashChange();
    } else if (window.location.hash === href) {
      this.onHashChange();
    } else {
      window.location.hash = href;
    }
  }
}
