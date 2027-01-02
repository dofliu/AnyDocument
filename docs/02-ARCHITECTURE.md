# 02 — 系統架構 (Architecture)

## 1. 總覽

```
┌──────────────────────────────────────────────────────────────┐
│  Web 前端 (web/)  — 檢視器 / 編輯器（Vanilla TS + Vite）       │
└──────────────▲───────────────────────────────────────────────┘
               │ REST / JSON
┌──────────────┴───────────────┐   ┌───────────────────────────┐
│  API 服務 anydoc.server       │   │  CLI anydoc.cli (Typer)    │
│  (FastAPI)                    │   │                           │
└──────────────▲───────────────┘   └────────────▲──────────────┘
               │                                │
┌──────────────┴────────────────────────────────┴──────────────┐
│  核心 anydoc.core                                              │
│   ├─ detect      格式辨識（magic bytes + 副檔名 + 內容探測）     │
│   ├─ model       統一文件模型 Document / Part / Metadata        │
│   ├─ registry    Handler 外掛註冊表 + 能力 (Capability) 查詢     │
│   ├─ convert     轉換圖 (ConversionGraph) 與路徑搜尋             │
│   ├─ ops         跨格式操作（文字擷取、縮圖、搜尋、diff）         │
│   └─ security    大小限制、ZIP bomb 防護、巨集剝除               │
└──────────────▲───────────────────────────────────────────────┘
               │ Handler 介面
┌──────────────┴───────────────────────────────────────────────┐
│  格式 Handlers anydoc.formats.*                                 │
│   pdf · docx · xlsx · pptx · csv · text · dxf · dwg · image ·   │
│   odf · legacy(doc/xls/ppt via LibreOffice) · rtf/html/epub     │
└──────────────▲───────────────────────────────────────────────┘
               │
   第三方函式庫 / 外部工具（選用）
```

## 2. 目錄結構

```
AnyDocument/
├─ CLAUDE.md                 # Routine 執行規範
├─ pyproject.toml
├─ src/anydoc/
│  ├─ __init__.py            # 公開 API：open(), convert(), detect()
│  ├─ core/ (detect.py, model.py, registry.py, convert.py, ops/, security.py, errors.py)
│  ├─ formats/ (pdf/, docx/, xlsx/, pptx/, csv/, text/, cad/, image/, odf/, legacy/, ...)
│  ├─ external/              # LibreOffice / Tesseract / ODA 外部工具包裝（可偵測是否存在）
│  ├─ pipeline/              # 批次管線
│  ├─ cli/                   # Typer CLI
│  └─ server/                # FastAPI
├─ web/                      # 前端
├─ tests/
│  ├─ fixtures/generate.py   # 以程式產生測試檔（不提交大型二進位檔）
│  ├─ unit/  integration/  e2e/
├─ scripts/make_test_report.py
└─ docs/ (01..04, PROGRESS.md, test-reports/)
```

## 3. 核心抽象

```python
class Capability(StrEnum):
    READ = "read"; WRITE = "write"; RENDER = "render"; EXTRACT_TEXT = "extract_text"
    EDIT = "edit"; CONVERT = "convert"; THUMBNAIL = "thumbnail"

@dataclass
class Metadata:
    format: str; mime: str; title: str | None; author: str | None
    created: datetime | None; modified: datetime | None
    page_count: int | None; extra: dict[str, Any]

@dataclass
class Part:          # 頁 / 工作表 / 投影片 / 圖層 / 配置 (layout)
    kind: str; index: int; name: str | None; size: tuple[float, float] | None

class Document(Protocol):
    path: Path | None
    format: str
    metadata: Metadata
    def parts(self) -> list[Part]: ...
    def text(self) -> str: ...
    def save(self, path: Path | None = None) -> Path: ...
    def close(self) -> None: ...

class FormatHandler(ABC):
    format_id: ClassVar[str]               # "pdf", "docx", ...
    extensions: ClassVar[tuple[str, ...]]
    mime_types: ClassVar[tuple[str, ...]]
    capabilities: ClassVar[frozenset[Capability]]
    @classmethod
    def sniff(cls, head: bytes, path: Path | None) -> float: ...   # 0..1 信心度
    def open(self, source: Path | bytes) -> Document: ...
    def create(self) -> Document: ...      # 若支援 WRITE
```

- 每個格式的 `Document` 子類別再提供**格式專屬的編輯 API**（例如 `PdfDocument.rotate_pages()`、
  `XlsxDocument.sheet("A").cell("B2").value = 3`），CLI 與 API 層直接對應這些方法。
- Handler 透過 `entry_points`（群組 `anydoc.formats`）註冊，第三方可擴充。

## 4. 轉換圖

- 每個轉換器宣告 `(src_format, dst_format, cost, requires_external)`。
- 內建轉換器由 `anydoc.converters.load_builtin_converters()` 載入全域轉換圖：以圖的實際內容判斷缺少哪些並補上（不靠旗標），
  先在暫存圖註冊完成再於鎖內一次加入，並行呼叫者不會看到只註冊一半的圖（T205）。
- `ConversionGraph.find_path(src, dst)` 以 Dijkstra 找最低成本路徑，跳過外部工具不存在的邊。
- 例：`dwg → dxf (ODA) → svg (ezdxf) → png (cairosvg)`；`pptx → pdf (LibreOffice) → png (pdfium)`。

## 5. 技術選型

| 用途 | 套件 | 授權 |
|------|------|------|
| PDF 讀寫/編輯 | pypdf | BSD |
| PDF 文字/表格位置 | pdfplumber | MIT |
| PDF 渲染 | pypdfium2 | Apache-2.0/BSD |
| PDF 產生/浮水印 | reportlab | BSD |
| DOCX | python-docx | MIT |
| XLSX | openpyxl；公式計算 `formulas` 或 `pycel` | MIT / EUPL→評估 |
| PPTX | python-pptx | MIT |
| CSV / 資料 | pandas、charset-normalizer | BSD / MIT |
| DXF | ezdxf（含 drawing addon、matplotlib 後端） | MIT |
| DWG | ODA File Converter 或 LibreDWG `dwg2dxf`（選用外部工具） | 外部 |
| 影像 | Pillow | HPND |
| 格式辨識 | 自寫 magic bytes + `filetype` | MIT |
| 舊版 Office / ODF→PDF | LibreOffice headless（選用外部工具） | MPL |
| OCR | Tesseract + pytesseract（選用） | Apache |
| CLI | Typer | MIT |
| API | FastAPI + Uvicorn | MIT/BSD |
| 前端 | TypeScript + Vite；試算表格線以自建或 MIT 元件 | MIT |
| 測試 | pytest、pytest-cov、hypothesis、Playwright | |
| 品質 | ruff、mypy | |

Python 版本：**≥ 3.11**（容器內為 3.13）。

## 6. 錯誤處理原則

- 例外階層：`AnyDocError` → `UnsupportedFormatError`、`CorruptFileError`、
  `ExternalToolMissingError`、`SecurityLimitError`、`OperationNotSupportedError`。
- 外部工具缺少時拋 `ExternalToolMissingError`，測試以 `pytest.mark.requires("libreoffice")` 自動 skip。

## 7. 安全

- 預設上限：單檔 200 MB、ZIP 解壓比 100:1、解壓總量 1 GB。
- Office 檔可剝除 `vbaProject.bin`；不執行任何巨集。
- `anydoc.core.security`（T104a）：`check_zip`（解壓比整體與單一項目，未壓縮 ≥ 1 MiB 才檢查比例；總量、項目數、`..`/絕對路徑；
  串流解壓驗證 CRC）、`find_macros`/`strip_macros`（OOXML：VBA 專案/簽章/vbaData 與其 `.rels`、關聯、Content_Types 一併移除，
  macroEnabled 內容類型轉為一般類型，`.docm`→`.docx` 等改名；ODF：`Basic/`、`Scripts/`、manifest 項目與 script 事件監聽；
  OLE 的 `_VBA_PROJECT` 與 Excel 4.0 巨集工作表無法安全移除，只回報）、`check_declared_type`（副檔名/宣告 MIME 與偵測格式比對，
  文字方言互混與常見合法情況放行）。伺服器上傳一律套用 `UploadPolicy`（`ANYDOC_ZIP_MAX_RATIO`、`ANYDOC_ZIP_MAX_TOTAL_MB`、
  `ANYDOC_ZIP_MAX_ENTRIES`、`ANYDOC_MACRO_POLICY=strip|reject|keep`、`ANYDOC_CHECK_TYPE`），錯誤碼：413 `zip_bomb`、
  422 `macros_not_allowed`、415 `format_mismatch`；`DocumentInfo` 以 `macros_removed`/`macros` 回報處理結果。
- 伺服器上傳檔存放於隔離暫存目錄，逾時自動清除。
- 資源上限（T104b）：`SessionStore` 的 `max_storage_bytes`（`ANYDOC_MAX_STORAGE_MB`，預設 10 GiB）以儲存目錄下所有檔案
  （上傳、`.versions/` 快照、`.cache/`、上傳中檔案）計算用量，上傳串流寫入時超過剩餘配額即中止並清除，回 507 `insufficient_storage`；
  轉換另開工作階段同樣受限，編輯前以 `ensure_capacity(檔案大小)` 確認快照放得下。`max_sessions`（`ANYDOC_MAX_SESSIONS`，預設 1000，
  上傳中者計入）超過回 429 `too_many_sessions`，`Retry-After` 為最早工作階段到期秒數。`anydoc.server.limits.RateLimiter`
  以用戶端 IP（`scope["client"]`）為鍵的 token bucket（`ANYDOC_RATE_LIMIT` 每分鐘次數，預設 600；`ANYDOC_RATE_BURST` 預設 120；
  代理標頭僅在 T108 設定受信任代理時採用），由 ASGI `RateLimitMiddleware` 套用，超過回 429 `rate_limited` 與 `Retry-After`、`X-RateLimit-Limit`；
  `/health` 不受限並回報 `storage_bytes`、`max_storage_bytes`、`max_documents`、`rate_limit_per_minute`、`rate_limit_burst`。三者設 0 皆停用。
- API 驗證（T104c）：`anydoc.server.auth`。`ANYDOC_API_KEYS`（逗號/空白分隔，每把 ≥ 16 字元、僅限 token 字元）設定後，
  每個請求須帶 `Authorization: Bearer <key>` 或 `X-API-Key: <key>`，否則回 401 `unauthorized`（`WWW-Authenticate: Bearer`）。
  金鑰只保存 SHA-256 摘要並以 `hmac.compare_digest` 逐一比對所有金鑰（不提早結束）；`ServerSettings.__repr__` 隱藏金鑰。
  `ANYDOC_PUBLIC_HEALTH`、`ANYDOC_PUBLIC_DOCS`（預設皆 true）決定 `/health` 與 `/openapi.json`、`/api/docs`、`/api/redoc` 是否免金鑰。
  中介層順序：速率限制 → 驗證 → 路由（猜金鑰會耗用速率限制）。啟用時 OpenAPI 宣告 `bearerAuth`/`apiKeyHeader` 安全機制。
  未設定金鑰即開發模式：`anydoc serve` 只允許綁定 loopback（127.0.0.0/8、::1、localhost），其他介面須加 `--allow-unauthenticated`。
- 反向代理（T108）：`anydoc.server.proxy`。`ANYDOC_TRUSTED_PROXIES`（逗號/空白分隔的 IP/CIDR，正規化去重；未設定 = 不信任任何代理）。
  `ProxyHeadersMiddleware` 為最外層中介層（代理 → 速率限制 → 驗證 → 路由）：只有連線對端屬於受信任網段時才讀 `Forwarded`
  （RFC 7239 `for=`，優先）或 `X-Forwarded-For`；鏈由右往左略過受信任位址，第一個非受信任位址即用戶端（左側偽造前綴無效），
  遇到 `unknown`/混淆值/無法解析的節點則停在最後一個受信任節點。`scope["client"]` 原地改寫為 `(client_ip, 0)`
  （Uvicorn 存取日誌與速率限制皆使用它），原始對端保存在 `scope["anydoc.peer"]`。`anydoc serve` 以 `proxy_headers=False`
  啟動 Uvicorn，避免其預設信任 127.0.0.1 的處理與本設定重疊。
- CORS（T109）：`anydoc.server.cors`（Starlette `CORSMiddleware`）。`ANYDOC_CORS_ORIGINS`（逗號/空白分隔，正規化為
  `scheme://host[:port]`：小寫、去除預設埠與結尾 `/`、去重；僅 http/https，拒絕路徑/查詢/片段/帳密/`null`/萬用子網域；
  `*` 允許所有來源且不可與其他來源混用；未設定 = 不開放跨來源）、`ANYDOC_CORS_MAX_AGE`（預檢快取秒數，預設 600、上限 86400），
  `anydoc serve --cors-origin`（可重複）覆寫環境變數。中介層順序：代理 → CORS → 速率限制 → 驗證 → 路由：預檢
  （`OPTIONS`＋`Origin`＋`Access-Control-Request-Method`）由 CORS 層直接回應、不需金鑰也不耗速率限制額度，401/429 錯誤帶 CORS 標頭。
  允許方法 GET/HEAD/POST/DELETE、標頭 `Authorization`/`X-API-Key`/`Content-Type`/`If-None-Match`；不使用 cookie，credentials 關閉；
  公開回應標頭 `Content-Disposition`、`ETag`、`Location`、`Retry-After`、`WWW-Authenticate`、`X-RateLimit-*`、`X-Text-*`、`X-Conversion-*`、`X-Converted-Format`。
- Web 前端（T110）：`web/`，Vanilla TypeScript + Vite（無 UI 框架），`npm ci` 安裝、`npm run dev`/`build`/`test`/`test:e2e`。
  `src/api.ts`（型別化 API 用戶端；錯誤轉為 `ApiError{status, code, message}`；上傳用 XMLHttpRequest 以回報進度；
  下載以 fetch 取得 Blob，才能帶 API 金鑰）、`src/router.ts`（hash 路由 `#/`、`#/docs/<id>`、`#/docs/<id>/<view>`，
  靜態檔即可部署、不需伺服器改寫規則）、`src/formats.ts`（格式 → 檢視：pdf/spreadsheet/document/presentation/cad/image/text/viewer，
  未知格式用通用檢視器）、`src/views/`（每個檢視為 `render(root, ctx) → cleanup`）。API 基底依序取
  `<meta name="anydoc-api-base">`、建置變數 `VITE_ANYDOC_API_BASE`、預設 `/api`；`vite`/`vite preview` 將 `/api` 代理到
  `ANYDOC_API_URL`（預設 `http://127.0.0.1:8000`），同源下不需 CORS；跨來源部署則設定 `ANYDOC_CORS_ORIGINS`（T109）。
  API 金鑰存於 sessionStorage，以 `X-API-Key` 送出；所有使用者資料以 `textContent` 寫入 DOM。
  測試：Vitest（jsdom）單元測試於 `web/tests/`，Playwright E2E 於 `web/e2e/`（`playwright.config.ts` 同時啟動 `anydoc serve` 與 Vite），
  pytest 的 `tests/e2e/test_web.py` 執行型別檢查、單元測試、建置與 E2E（缺 npm 或 `web/node_modules` 時 skip）。
- API 路由：文件集合為 `/docs`（`POST /docs` 上傳、`/docs/{id}`、`/docs/{id}/download`），因此互動式 API 文件改掛在
  `/api/docs`（Swagger）與 `/api/redoc`，OpenAPI 於 `/openapi.json`；錯誤一律回傳 `{"error": {"code", "message"}}`。
  伺服器相依套件（FastAPI、Uvicorn、python-multipart）為選用 extra `server`。
- 檢視端點（`anydoc.server.views`，可脫離框架單獨使用）：`/docs/{id}/info`、`/parts`、`/text`（`offset`/`limit` 字元視窗、`format=plain`）、
  `/render`（可渲染單位清單）與 `/render/{part}`（`format=png|jpeg|webp|svg`、`size` 16–4096，含 ETag/304）。Office/ODF/RTF 經 LibreOffice
  轉 PDF 後渲染，PDF 快取於工作階段目錄 `.cache/`（以檔案 mtime+size 為鍵）。上傳的 SVG 原樣回傳但加上 CSP `sandbox` 與 `nosniff`。
- 試算表查詢（`anydoc.server.sheets`，T113）：`/docs/{id}/sheets`、`/docs/{id}/cells?sheet=&range=&styles=`；`styles=true` 另外回傳
  有格式的空白儲存格（`type: "blank"`，XLSX/XLS）。`column_widths` 會展開共用的 `<col min max>`（至第 256 欄或最後使用欄），
  修改其中一欄時先拆分該項目，避免寫出重疊的 `<col>`。
- 試算表格線幾何（T113e）：前端 `web/src/spreadsheet-axis.ts` 的 `Axis` 描述一個方向的列或欄（大小 0 = 隱藏），虛擬化、捲動、
  鍵盤移動與凍結位置都由它計算，不得再假設固定列高。凍結的列/欄以 `position: sticky` 固定且永遠渲染，合併儲存格依窗格分段
  （`mergeLayout` 的 `piece`）。伺服器的凍結列欄數一律以 `formats.xlsx.style.frozen_counts` 取得：`pane.topLeftCell`
  是捲動後顯示的第一格，不等於凍結位置。
- 試算表剪貼簿（T113f）：`web/src/spreadsheet-clipboard.ts`。剪貼簿放 TSV（顯示文字）與自訂型別 `application/x-anydoc-clip`（本次複製的 id）；
  公式與型別留在前端模組內，貼上時 id 相符才使用，否則一律視為外部文字。公式的相對參照由伺服器調整：`set_range` 的 `source`
  （複製來源範圍）→ `formats.xlsx.structure.translate_formula`，前端不解析公式。`rows` 的項目除純量外可為 `{"type": "text"|"date", "value"}`：
  `text` 不會被當成公式或錯誤值，`date` 為 ISO 8601。
- 剪下並移動（T113g）：`anydoc.formats.xlsx.move`，編輯操作 `move_range`。參照的新位置一律由 `Move.locate` 決定（完整位於來源
  → 跟著移動；完整位於目的地 → `#REF!`；邊緣往外移 → 擴大；其餘不變），公式文字由 `move_formula` 改寫，走訪沿用 `structure` 的
  `_rewrite_*`。所有檢查在變更前完成。條件式格式與資料驗證的公式相對於範圍左上角，以 `spread` 表示同一段文字被多少列欄使用。
  前端只送出一個 `move_range`，不自行搬移內容；剪下狀態屬於檢視，文件有任何其他變更即取消。
- 貼上時帶入格式（T113h）：`anydoc.formats.xlsx.copy_formats`，編輯操作 `copy_formats`（樣式與合併儲存格，不含值；`to` 為左上角或來源整數倍的範圍）。
  前端貼上時先送 `copy_formats` 再送 `set_range`（同一復原步驟），目的地完整涵蓋的合併儲存格被取代，只涵蓋一部分則拒絕。格式在貼上時才由伺服器
  自來源讀取，因此 `Clip.formats` 記錄來源工作表名稱與文件版本，`samePlaces` 由版本歷史判斷其間的操作是否可能搬動儲存格；不確定時只貼上內容
  並說明。新增編輯操作時，若不會搬動儲存格或合併範圍，應加入 `KEEPS_PLACES`。「只貼上值」（Ctrl+Shift+V）時瀏覽器只提供純文字，改以文字比對本次複製。
- 編輯端點（`anydoc.server.edits`，可脫離框架單獨使用）：`GET /docs/{id}/operations`（該格式可用操作與參數 JSON Schema）、
  `POST /docs/{id}/edit`（body `{"operations": [{"op": "rotate_pages", "params": {...}}]}`，最多 100 個，依序套用為一個可復原步驟，
  任一失敗則文件不變；參數以 pydantic 白名單模型驗證（`extra="forbid"`），不開放 `font_path`、`password` 等伺服器端選項）、
  `GET /history`、`POST /undo`、`POST /redo`（無可復原/重做時 409）。套用前將現行檔複製為工作階段 `.versions/v<n>.snap`，
  `history.json` 記錄 undo/redo 堆疊（版本號不重複使用、新編輯清除 redo、保留 `ANYDOC_MAX_HISTORY` 步，預設 20）。
  結果寫入暫存檔後以 `os.replace` 原子替換並保證 mtime 改變，使渲染/轉換快取與 ETag 失效；編輯結果亦受單檔大小上限約束（413）。
  可編輯格式：PDF（18 種操作）、DOCX（34 種：段落/標題/清單/分頁、尋找取代、表格、頁面設定/頁首頁尾/頁碼、目錄、
  追蹤修訂接受/拒絕、註解、文件屬性；越界索引一律回 `invalid_operation`；需伺服器端檔案來源的 `add_image` 不開放）、
  XLSX（37 種，單一操作上限 `MAX_XLSX_CELLS`）、PPTX（16 種）、DXF（34 種：圖層新增/修改/更名/刪除/清除/目前圖層、
  LINE/CIRCLE/ARC/LWPOLYLINE/TEXT/MTEXT 新增、圖元修改/刪除/移動/旋轉/縮放/複製、圖塊定義/屬性定義/更名/刪除/清除/插入/
  屬性值/插入點變換/分解、尺寸標註（T107b，7 種）：線性/對齊/半徑/直徑標註新增、覆寫文字、重繪、刪除；座標須有限且 |值| ≤ 1e12、單一操作 handle/頂點 ≤ `MAX_DXF_HANDLES`（10,000）、文字 ≤ `MAX_DXF_TEXT`、
  `explode` 先估算產生圖元數，超過 `MAX_DXF_EXPLODE`（100,000）或巢狀過深即拒絕）。DWG 工作階段不可編輯（需先轉 DXF）。
