/** Services shared by the views. */

import type { ApiClient, FormatInfo } from "./api";
import type { Route } from "./router";

/** Kind of a notification banner. */
export type NoticeKind = "info" | "error";

/** What every view receives from the application shell. */
export interface AppContext {
  api: ApiClient;
  /** The server's format list (fetched once, then cached). */
  formats(): Promise<FormatInfo[]>;
  /** Go to a route; `replace` replaces the current history entry. */
  navigate(route: Route, replace?: boolean): void;
  /** The `href` of a route. */
  href(route: Route): string;
  /** Show a notification banner. */
  notify(message: string, kind?: NoticeKind): void;
}
