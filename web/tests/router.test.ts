import { afterEach, describe, expect, it, vi } from "vitest";
import { parseRoute, routeHref, Router, type Route } from "../src/router";

describe("parseRoute", () => {
  it.each([
    ["", { name: "home" }],
    ["#", { name: "home" }],
    ["#/", { name: "home" }],
    ["#/?x=1", { name: "home" }],
    ["#/docs/abc123", { name: "document", id: "abc123", view: null }],
    ["#/docs/abc123/", { name: "document", id: "abc123", view: null }],
    ["#/docs/abc_12-3/pdf", { name: "document", id: "abc_12-3", view: "pdf" }],
    ["#/docs/a/spreadsheet?tab=2", { name: "document", id: "a", view: "spreadsheet" }],
    ["/docs/a/cad", { name: "document", id: "a", view: "cad" }],
  ] as [string, Route][])("parses %j", (hash, route) => {
    expect(parseRoute(hash)).toEqual(route);
  });

  it.each([
    "#/nope",
    "#/docs",
    "#/docs/abc/unknown-view",
    "#/docs/abc/pdf/extra",
    "#/docs/a%2Fb",
    "#/docs/%E0%A4%A",
    "#/docs/<script>",
    "#/docs/" + "x".repeat(129),
  ])("rejects %j", (hash) => {
    expect(parseRoute(hash).name).toBe("not-found");
  });
});

describe("routeHref", () => {
  it.each([
    [{ name: "home" }, "#/"],
    [{ name: "document", id: "abc", view: null }, "#/docs/abc"],
    [{ name: "document", id: "abc", view: "pdf" }, "#/docs/abc/pdf"],
    [{ name: "not-found", path: "/x" }, "#/x"],
  ] as [Route, string][])("builds %j", (route, href) => {
    expect(routeHref(route)).toBe(href);
  });

  it("round-trips document routes", () => {
    const route: Route = { name: "document", id: "Ab-9_z", view: "presentation" };
    expect(parseRoute(routeHref(route))).toEqual(route);
  });
});

describe("Router", () => {
  let router: Router | null = null;
  afterEach(() => {
    router?.stop();
    router = null;
    window.location.hash = "";
  });

  it("reports the current route on start and on hash changes", async () => {
    const seen: Route[] = [];
    window.location.hash = "#/docs/abc";
    router = new Router((route) => seen.push(route));
    router.start();
    expect(seen.at(-1)).toEqual({ name: "document", id: "abc", view: null });
    router.navigate({ name: "home" });
    await vi.waitFor(() => expect(seen.at(-1)).toEqual({ name: "home" }));
  });

  it("replaces the history entry", () => {
    const seen: Route[] = [];
    router = new Router((route) => seen.push(route));
    router.start();
    const length = window.history.length;
    router.navigate({ name: "document", id: "x", view: "pdf" }, true);
    expect(window.location.hash).toBe("#/docs/x/pdf");
    expect(window.history.length).toBe(length);
    expect(seen.at(-1)).toEqual({ name: "document", id: "x", view: "pdf" });
  });

  it("re-renders when navigating to the current route", () => {
    const seen: Route[] = [];
    window.location.hash = "#/";
    router = new Router((route) => seen.push(route));
    router.start();
    const before = seen.length;
    router.navigate({ name: "home" });
    expect(seen.length).toBe(before + 1);
  });

  it("stops listening", async () => {
    const listener = vi.fn();
    router = new Router(listener);
    router.start();
    router.stop();
    listener.mockClear();
    window.location.hash = "#/docs/zzz";
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(listener).not.toHaveBeenCalled();
  });
});
