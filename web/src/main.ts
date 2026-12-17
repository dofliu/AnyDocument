import "./style.css";
import { mountApp } from "./app";
import { resolveApiBase } from "./config";

const root = document.querySelector<HTMLElement>("#app");
if (root) {
  mountApp(root, { apiBase: resolveApiBase(document, import.meta.env.VITE_ANYDOC_API_BASE) });
}
