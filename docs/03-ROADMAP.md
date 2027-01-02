# 03 — 工作清單 (Roadmap)

> **Routine 每次執行只完成「一項」工作。** 依序挑選第一個狀態為 `[ ]` 且相依工作皆為 `[x]` 的項目。
> 規範見 [CLAUDE.md](../CLAUDE.md)。

狀態標記：`[ ]` 未開始 · `[~]` 進行中（上次未完成，下次優先接續）· `[x]` 完成 · `[!]` 受阻（附原因）

工作太大無法一次完成時，拆成 `T0xxa`、`T0xxb`… 子項插入原位置，本次只完成第一個子項。

---

## 待修問題 — 自我測試發現（優先處理）

由 `python scripts/selftest.py` 發現的問題，編號 `T2xx`，排在所有 Phase 之前，因此會優先被挑選。
每項以 `selftest: <check id>` 標明對應的檢查，修好的驗收條件是該檢查通過（並加上回歸測試）。

- [x] **T201 DXF 中文文字渲染成方框**：DXF/DWG 渲染（PNG/SVG/PDF）時中文 TEXT/MTEXT 全部顯示為相同的方框（缺字形），系統已有 CJK 字型（如 WenQuanYi）仍未使用；需讓 ezdxf drawing 的字型對應可找到 CJK 字型（優先系統字型，找不到時使用 `tests/fixtures/fonts` 同授權的後備字型或明確降級並記錄警告），並加回歸測試比較不同中文字串的渲染結果。selftest: `quality.dxf_cjk_text`。相依：T020（由 2026-12-17 自我測試發現）
  - 完成（2026-12-18）：新增 `anydoc.formats.dxf.fonts` 逐字元 CJK 後備字型（`ANYDOC_CJK_FONT` → matplotlib 已知 CJK 字族 → 常見安裝路徑），缺字以後備字型繪製並依大寫高度縮放；找不到時記錄警告並維持原行為。
- [x] **T202 並行渲染使伺服器崩潰**：同一時間對 `GET /docs/{id}/render/{part}` 發出多個請求（瀏覽器檢視器同時載入頁面與縮圖時即會發生）會讓 `anydoc serve` 行程以 `corrupted double-linked list` 等記憶體錯誤崩潰（pypdfium2/PDFium 非執行緒安全，伺服器在執行緒池中並行呼叫）；影響：任何使用者可讓服務中斷（可用性/DoS），前端 E2E 偶發失敗（T111 報告所記錄的偶發失敗即此原因）。需讓所有 PDFium 呼叫（渲染、縮圖、OCR 前渲染、PDF→影像轉換等）以全域鎖序列化或改用行程隔離，並加回歸測試（多執行緒並行渲染同一/不同 PDF 不失敗）。selftest: `quality.concurrent_render`。相依：T101（由 2026-12-20 執行 T112a 時發現）
  - 完成（2026-12-21）：新增 `anydoc.formats.pdf.pdfium`（`PDFIUM_LOCK` 全域可重入鎖、`render_pages` 在鎖內開檔/渲染/複製影像/關閉所有原生物件），`PdfDocument.render_page`（檢視、縮圖、PDF→影像轉換）、OCR 前渲染、遮蔽全部改走此入口。
- [x] **T203 工作表改名時具名範圍等參照未更新**：`rename_sheet` 只改寫儲存格公式，具名範圍、圖表資料來源、條件式格式、資料驗證、陣列公式、表格公式、超連結與樞紐分析來源仍指向舊名稱；影響：以介面或 API 改名後，使用具名範圍的公式會計算錯誤、圖表失去資料。可沿用 `anydoc.formats.xlsx.structure` 走訪各處公式文字的方式。selftest: `sheet.xlsx.rename_references`。相依：T060（由 2026-12-25 自我測試發現）
  - 完成（2026-12-26）：`anydoc.formats.xlsx.structure` 新增 `rename_references`／`rename_formula`，與插入/刪除列欄共用同一套走訪：儲存格與陣列公式、具名範圍（全域/工作表）、條件式格式、資料驗證、表格公式、圖表（含圖表工作表）、超連結、樞紐分析來源與樞紐分析圖來源；支援 `S1:S3!A1` 跨工作表範圍，字串常值與外部活頁簿參照不變更。
- [x] **T204 刪除工作表後參照未變成 `#REF!`**：`delete_sheet` 只移除工作表，其他工作表的公式、具名範圍、圖表、條件式格式、資料驗證等仍保留指向已刪除工作表的文字（如 `=Data!A1`）；影響：之後新增同名工作表時舊公式會悄悄改算新工作表的內容，與試算表軟體（參照變成 `#REF!`）不同，且輸出檔含指向不存在工作表的參照。可沿用 `anydoc.formats.xlsx.structure` 的 `_rewrite_workbook`；需處理 `S1:S3!A1` 端點被刪除時縮小範圍，以及工作表專屬具名範圍。selftest: `sheet.xlsx.delete_references`。相依：T060（由 2026-12-26 自我測試發現）
  - 完成（2026-12-27）：`anydoc.formats.xlsx.structure` 新增 `delete_references`／`delete_formula`，沿用同一套走訪：儲存格與陣列公式、具名範圍、條件式格式、資料驗證、表格公式、圖表、超連結的參照變成 `#REF!`；已刪除工作表上的表格（結構化參照）與專屬具名範圍一併失效；`S1:S3!A1` 端點被刪除時縮小為相鄰工作表；樞紐分析來源失效但保留快取資料，樞紐分析圖改為一般圖表。刪除唯一可見的工作表現在會被拒絕。
- [x] **T205 轉換測試依賴執行順序**：先執行 `tests/unit/core` 再執行 `tests/unit/server/test_conversions.py`、`test_conversion_parts.py`（例如 `pytest tests/unit/core tests/unit/server/test_conversions.py tests/unit/server/test_conversion_parts.py`）會有 5 項失敗，內建轉換器查不到（`No conversion path from csv to json`）；單獨執行 `test_conversions.py` 或完整套件的預設順序則通過。影響：無法只跑部分測試或平行分組執行，也可能掩蓋 `load_builtin_converters` 的載入狀態問題（`_loaded` 旗標與轉換圖內容不一致）。驗收：上述指令通過，且各測試檔可獨立及任意順序執行。自我測試不執行 pytest，故無對應 selftest 檢查。相依：T031（由 2026-12-27 執行 T204 時發現）
  - 完成（2026-12-28）：`load_builtin_converters` 改以轉換圖的實際內容判斷並補齊缺少的內建轉換器（移除 `_loaded` 旗標），在暫存圖註冊完成後於鎖內一次加入，並行首次載入不會看到半成品；測試樣本改由各 pytest 行程與自我測試各自產生於獨立目錄，可平行分組執行。

- [ ] **T206 首次並行渲染 DXF 回 HTTP 500**：伺服器啟動後第一批 DXF/DWG 渲染請求同時到達時（檢視器會同時載入頁面與縮圖），部分 `GET /docs/{id}/render/{part}` 回 500，例外為 `AttributeError: cmap`、`TTLibError: illegal use of getGlyphOrder()` 或 `table__g_l_y_f` 缺少 `glyphs`，發生於 ezdxf/fontTools 建立字型快取（`anydoc.formats.dxf.fonts._create_cache` → `TTFontRenderer`）。影響：檢視器顯示「無法渲染」，重新整理後正常；字型載入後不再發生。推測原因：多執行緒共用同一個延遲載入的 `TTFont`，需以鎖保護字型快取的建立（並確認轉換與縮圖路徑也受保護）。重現：15 個全新行程各以 6 執行緒送出 30 個並行渲染請求，4 個行程出現失敗（需為冷啟動，`quality.concurrent_render` 在已暖機的伺服器上測不到）。執行時新增冷啟動的自我測試 `quality.dxf_cold_render`（重複多個全新行程以提高偵測率）與固定時序的回歸測試。相依：T101, T201（2027-01-02 錄製功能展示影片時發現）

- [ ] **T207 DXF 新增標註時數值可能放大 100 倍**：未指定 `style` 時，新增標註採用圖檔的目前標註樣式（`$DIMSTYLE`）；以 `ezdxf.new(setup=True)` 產生的圖檔目前樣式為 `EZDXF`（`dimlfac`=100，供公尺圖面標註公分），因此毫米圖面中長度 200 的線標成 `20000`、直徑 64 標成 `Ø6400`，改用 `style: "Standard"` 則正確。採用目前樣式本身與 CAD 軟體一致，執行時需先決定處理方式：至少在新增標註的結果與 `/entities` 提供 `dimlfac`（顯示倍率），並評估樣式倍率與 `$INSUNITS` 不符時提出警告或提供倍率覆寫；不得改變使用者圖檔中刻意設定的倍率。自我測試新增 `quality.dxf_dimension_scale`。相依：T085, T107b（2027-01-02 錄製功能展示影片時發現）

## Phase 0 — 專案基礎

- [x] **T001 專案骨架**
  - 相依：無
  - 內容：`pyproject.toml`（hatchling、`src/` layout、套件名 `anydoc`、extras `dev`）；ruff、mypy、pytest、pytest-cov 設定；
    `src/anydoc/__init__.py`（`__version__`）；`tests/` 結構；`.gitignore`；GitHub Actions CI（lint + typecheck + test）。
  - 驗收：`pip install -e ".[dev]"` 成功；`ruff check`、`mypy src`、`pytest` 全部通過（至少 1 個 smoke test）。

- [x] **T002 統一文件模型與例外**
  - 相依：T001
  - 內容：`core/model.py`（`Capability`、`Metadata`、`Part`、`Document` 基底類別）、`core/errors.py` 例外階層（見架構 §6）。
  - 驗收：單元測試涵蓋模型建立、序列化為 dict/JSON、例外繼承關係。

- [x] **T003 Handler 註冊表與格式辨識**
  - 相依：T002
  - 內容：`core/registry.py`（註冊、依 format/副檔名/MIME 查詢、entry_points 載入）；`core/detect.py`
    （magic bytes：PDF、ZIP-based OOXML/ODF 依內部檔名分辨 docx/xlsx/pptx/odt…、OLE2、DXF 文字頭、DWG `AC10xx`、PNG/JPG…；
    文字類以內容探測）；公開 `anydoc.detect(path)`、`anydoc.open(path)`。
  - 驗收：對每種格式的樣本（可用最小位元組串）辨識正確；副檔名錯誤時仍以內容為準；未知格式拋 `UnsupportedFormatError`。

- [x] **T004 測試樣本產生器**
  - 相依：T001
  - 內容：`tests/fixtures/generate.py` 以程式產生 docx/xlsx/pptx/pdf/csv(UTF-8, UTF-8-BOM, Big5)/dxf/png/txt/json 等樣本到
    `tests/fixtures/generated/`（git ignore），提供 pytest fixture `sample(fmt)`；內容需含中文。
  - 驗收：`pytest` 執行時自動產生；每種樣本可被對應函式庫開啟。

- [x] **T005 測試報告產生器**
  - 相依：T001
  - 內容：`scripts/make_test_report.py`：執行 ruff、mypy、pytest（`--junitxml` + coverage json），輸出
    `docs/test-reports/<YYYY-MM-DD>_<TaskID>.md`（格式見 `docs/04-TESTING.md` §4），並更新 `docs/test-reports/INDEX.md`。
  - 驗收：執行 `python scripts/make_test_report.py --task T005 --title "..."` 產生正確報告。

- [x] **T006 CLI 骨架**
  - 相依：T003
  - 內容：Typer 應用 `anydoc`，指令：`formats`（列出支援格式與能力）、`detect <file>`、`info <file>`（JSON 輸出 metadata/parts）。
  - 驗收：CliRunner 測試涵蓋各指令與錯誤輸出（非零結束碼）。

- [x] **T007 外部工具偵測層**
  - 相依：T002
  - 內容：`external/`：LibreOffice、Tesseract、ODA File Converter、LibreDWG 的存在偵測與執行包裝（逾時、暫存目錄）；
    pytest marker `requires(tool)` 自動 skip。
  - 驗收：存在/不存在兩種情境皆有測試（以 monkeypatch 模擬）。

## Phase 1 — 讀取與檢視（各格式 Handler）

- [x] **T010 CSV/TSV Handler**：編碼偵測（UTF-8、BOM、Big5、CP950）、分隔符號偵測、型別推斷、讀寫、`parts()`=單一表格。相依：T003, T004
- [x] **T011 Text 系列 Handler**：TXT、Markdown、JSON、XML、YAML 讀寫與結構化（JSON/YAML→dict，XML→樹）。相依：T003
- [x] **T012 DOCX 讀取**：段落（含樣式/標題層級）、表格、圖片清單、頁首頁尾、註腳、核心屬性；`text()` 保留閱讀順序。相依：T003, T004
- [x] **T013 XLSX 讀取**：工作表、使用範圍、儲存格值/型別/公式/快取值、合併儲存格、樣式摘要、定義名稱。相依：T003, T004
- [x] **T014 PPTX 讀取**：投影片、版面配置名稱、圖形樹（文字框/圖片/表格/圖表）、備忘稿、文字擷取。相依：T003, T004
- [x] **T015 PDF 讀取**：中繼資料、頁數、頁面尺寸/旋轉、文字擷取（含座標）、影像清單、是否加密。相依：T003, T004
- [x] **T016 PDF 頁面渲染**：pypdfium2 渲染指定頁為 PNG（DPI、縮放），回傳 bytes/儲存。相依：T015
- [x] **T017 舊版 DOC/XLS/PPT**：透過 LibreOffice 轉為 OOXML 後交給對應 Handler；工具不存在時拋 `ExternalToolMissingError`。相依：T007, T012, T013, T014
- [x] **T018 ODF（ODT/ODS/ODP）**：讀取（odfpy 或直接解析 XML）文字/表格/投影片結構。相依：T003
- [x] **T019 DXF 讀取**：版本、單位、圖層（顏色/線型/開關）、圖元統計與清單、圖塊、配置 (layouts)、文字擷取（TEXT/MTEXT/屬性）。相依：T003, T004
- [x] **T020 DXF 渲染**：ezdxf drawing addon 輸出 SVG、PNG、PDF；可指定配置與圖層。相依：T019
- [x] **T021 DWG 支援**：偵測 DWG 版本；透過 ODA File Converter 或 LibreDWG 轉 DXF 後開啟；工具不存在時優雅降級（僅回傳版本中繼資料）。相依：T007, T019
- [x] **T022 影像 Handler**：PNG/JPG/TIFF(多頁)/BMP/WebP/GIF/SVG；中繼資料、EXIF、縮放、旋轉、格式轉換。相依：T003, T004
- [x] **T023 RTF/HTML/EPUB 讀取**：文字與結構擷取。相依：T003

## Phase 2 — 統一 API 與轉換

- [x] **T030 統一文字擷取 API**：`anydoc.extract_text(path)` 與 CLI `anydoc text`；所有已完成 Handler 的整合測試。相依：T010–T016, T019
- [x] **T031 轉換圖引擎**：`ConversionGraph`、Dijkstra 路徑、略過缺少外部工具的邊；CLI `anydoc convert in out`。相依：T003, T007
- [x] **T032 Office/ODF → PDF**：LibreOffice headless 轉換器註冊進轉換圖。相依：T031
- [x] **T033 PDF ↔ 影像**：PDF→PNG（每頁）、影像→PDF（多張合一）。相依：T016, T022, T031
- [x] **T034 DOCX ↔ Markdown / HTML**：雙向轉換（標題、清單、表格、粗斜體、圖片）。相依：T012, T031
- [x] **T035 XLSX/CSV/JSON 互轉**：含多工作表→多 CSV、指定工作表、型別保留。相依：T010, T013, T031
- [x] **T036 縮圖與預覽影像**：所有格式產生縮圖（PPTX 投影片經 PDF 渲染；DXF 經 T020）。相依：T020, T032, T033
- [x] **T037 影像格式直接互轉**：PNG/JPEG/GIF/BMP/WebP/TIFF 之間以 Pillow 直接轉換（目前轉換圖只能經 PDF 中轉，多一次編碼且失去透明度與多影格），並處理 RGBA→JPEG 去透明背景。相依：T022, T031（由 T102 執行時新增）

## Phase 3 — 編輯功能

### PDF
- [x] **T040 PDF 頁面操作**：合併、分割、擷取、旋轉、重新排序、刪除、插入空白頁；CLI `anydoc pdf ...`。相依：T015
- [x] **T041 浮水印 / 頁首頁尾 / 頁碼**（文字與影像浮水印，支援中文字型）。相依：T040
- [x] **T042 加密 / 解密 / 權限**。相依：T040
- [x] **T043 表單欄位**：列出、填寫、扁平化。相依：T040
- [x] **T044 註解**：讀取所有註解；新增螢光、文字註解、矩形、圖章。相依：T040
- [x] **T045 書籤（大綱）讀寫**。相依：T040
- [x] **T046 PDF 表格擷取**（pdfplumber）→ CSV/XLSX。相依：T015, T035
- [x] **T047 OCR**：Tesseract（chi_tra + eng）產生可搜尋 PDF；工具缺少時 skip。相依：T007, T016
- [x] **T048 壓縮 / 最佳化**（影像重新取樣、移除重複物件）。相依：T040
- [x] **T049 遮蔽 (Redaction)**：依文字/區域真正移除內容並驗證不可擷取。相依：T040

### Word / DOCX
- [x] **T050 DOCX 建立與基本編輯**：新文件、段落、標題、文字格式、清單、分頁。相依：T012
- [x] **T051 尋找與取代**（跨 run 合併、保留格式、支援正規表示式、含表格與頁首頁尾）。相依：T050
- [x] **T052 表格與圖片**：建立/編輯表格（合併儲存格、框線）、插入圖片（尺寸）。相依：T050
- [x] **T053 頁首頁尾、分節、版面**：紙張大小、方向、邊界、頁碼欄位。相依：T050
- [x] **T054 目錄產生**（TOC 欄位 + 依標題產生靜態目錄）。相依：T050
- [x] **T055 追蹤修訂與註解**：讀取修訂/註解；接受/拒絕全部修訂；新增註解。相依：T050
- [x] **T056 合併列印**：DOCX 範本 + CSV/XLSX 資料 → 多份 DOCX 或單一合併文件 / PDF。相依：T051, T035

### Excel / XLSX
- [x] **T060 XLSX 建立與編輯**：儲存格/範圍寫入、新增/刪除/重新命名/複製工作表、插入/刪除列欄。相依：T013
- [x] **T061 公式計算引擎**：評估工作簿公式（評估 `formulas` 套件授權後選用），支援常用函數，與 LibreOffice 結果比對。相依：T060
- [x] **T062 格式與版面**：數值格式、字型、框線、填色、對齊、欄寬列高、凍結窗格、隱藏。相依：T060
- [x] **T063 排序 / 篩選 / 移除重複**（寫回工作表、AutoFilter）。相依：T060
- [x] **T064 圖表建立**：長條、折線、圓餅、散佈圖。相依：T060
- [x] **T065 條件式格式與資料驗證**。相依：T062
- [x] **T066 樞紐分析**（pandas 計算，輸出為新工作表）。相依：T060, T035

### PowerPoint / PPTX
- [x] **T070 投影片管理**：新增（依版面配置）、刪除、複製、重新排序、備忘稿編輯。相依：T014
- [x] **T071 文字與圖形**：文字方塊、格式、圖片、基本圖形、位置大小。相依：T070
- [x] **T072 表格與圖表**。相依：T071
- [x] **T073 版面/母片/主題套用**、以範本產生簡報（大綱 JSON → PPTX）。相依：T071

### CSV
- [x] **T080 CSV 資料操作**：篩選、排序、去重、欄位選取/改名、join、group-by 統計；CLI `anydoc csv ...`。相依：T010

### CAD
- [x] **T081 圖層管理**：新增/改名/刪除、顏色、線型、開關、凍結、鎖定。相依：T019
- [x] **T082 圖元編輯**：新增/修改/刪除 LINE、CIRCLE、ARC、LWPOLYLINE、TEXT、MTEXT；移動/旋轉/縮放/複製。相依：T019
- [x] **T083 量測**：兩點距離、聚合線長度、封閉區域面積、邊界框、圖元查詢（點選範圍）。相依：T019
- [x] **T084 圖塊**：定義、插入、屬性讀寫、分解。相依：T082
- [x] **T085 尺寸標註**：讀取量測值、建立線性/對齊/半徑標註。相依：T082
- [x] **T086 非 Unicode 字碼頁圖面的名稱解碼**：R12/R2000 等非 Unicode 字碼頁 DXF 中，中文圖層/圖塊/線型名稱以 `\U+XXXX` 跳脫儲存，重開後 `layers()`、圖元 `layer`、`select(layer=...)` 取得的是跳脫字串而非原名稱；讀取時解碼並確保圖層管理、圖元篩選、量測篩選以原名稱運作（往返測試涵蓋 R12/R2000）。相依：T082（由 T083 執行時新增）

## Phase 4 — API 服務

- [x] **T100 FastAPI 骨架**：健康檢查、上傳（大小限制）、文件工作階段儲存（暫存目錄 + TTL）、下載、OpenAPI。相依：T003
- [x] **T101 檢視端點**：`/docs/{id}/info`、`/parts`、`/text`、`/render/{part}`（PNG/SVG）。相依：T100, T036
- [x] **T102 轉換端點**：`/docs/{id}/convert?to=`。相依：T100, T031
- [x] **T102b 部分轉換警示**：轉換只輸出第一頁/第一張工作表時，回應以 `X-Conversion-Partial`、`X-Conversion-Part-Unit`、`X-Conversion-Parts-Total` 標示，`/conversions` 清單以 `single_part` 標出這類目標；完整多檔輸出見 T105。相依：T102（由 T102 執行後依使用者回饋新增）
- [x] **T103 編輯端點**：以「操作 (operation) JSON」描述編輯，對應各格式編輯 API，支援 undo（版本快照）。相依：T100, T040, T050, T060, T070, T082（工作量過大，由 T103a 執行時拆為 T103a–T103e）
  - [x] **T103a 編輯框架＋PDF 操作**：`POST /docs/{id}/edit`（操作 JSON 批次、全有或全無、參數白名單驗證）、`GET /operations`（操作與參數 JSON Schema）、`GET /history`、`POST /undo`/`/redo`（工作階段 `.versions/` 版本快照，上限 `ANYDOC_MAX_HISTORY`）；PDF 18 種操作（頁面旋轉/排序/刪除/插入/合併其他工作階段、浮水印/頁首頁尾/頁碼、註解、書籤、表單）。相依：T100, T040
  - [x] **T103b DOCX 編輯操作**：段落/標題/清單/分頁新增、尋找取代、表格、頁面設定、追蹤修訂接受/拒絕、註解。相依：T103a, T050（34 種操作；`add_image` 未開放，待 T114 上傳圖片流程）
  - [x] **T103c XLSX 編輯操作**：儲存格/範圍寫入、工作表管理、列欄插入刪除、格式、排序篩選。相依：T103a, T060（36 種操作，另含合併儲存格、圖表、條件式格式、資料驗證、樞紐分析；單一操作上限 100,000 格）
  - [x] **T103d PPTX 編輯操作**：投影片新增/刪除/複製/排序、備忘稿、文字方塊與圖形。相依：T103a, T070（16 種操作；`add_picture` 未開放，待 T114 上傳圖片流程；表格/圖表/背景/佈景主題見 T106）
  - [x] **T103e DXF 編輯操作**：圖層管理、圖元新增/修改/刪除/變換、圖塊插入。相依：T103a, T082（27 種操作；`explode` 預估產生圖元數上限 100,000；DWG 工作階段不開放編輯；標註操作與圖元查詢端點見 T107）
- [x] **T104 安全強化**：ZIP bomb、巨集剝除、MIME 驗證、速率限制；並加上儲存總量/工作階段數上限與 API 驗證（T100 骨架僅限制單檔大小、無驗證，預設只綁定 127.0.0.1）。相依：T100（工作量過大，由 T104a 執行時拆為 T104a–T104c）
  - [x] **T104a 上傳安全：ZIP bomb、巨集剝除、MIME 驗證**：`anydoc.core.security`（`check_zip` 解壓比/總量/項目數/路徑跳脫＋串流 CRC 驗證；`find_macros`/`strip_macros` 處理 OOXML VBA 與 ODF Basic/Scripts，OLE 與 XLM 巨集僅偵測回報；`check_declared_type` 副檔名與宣告 MIME 比對）；上傳流程套用 `UploadPolicy`（`ANYDOC_ZIP_MAX_*`、`ANYDOC_MACRO_POLICY=strip|reject|keep`、`ANYDOC_CHECK_TYPE`），回應新增 `macros_removed`/`macros`，錯誤碼 `zip_bomb`/`macros_not_allowed`/`format_mismatch`。相依：T100
  - [x] **T104b 資源上限與速率限制**：儲存總量上限、工作階段數上限（超過回 507/429）、每個用戶端（IP）的請求速率限制（token bucket，`Retry-After`），設定以 `ANYDOC_*` 環境變數提供，`/health` 顯示用量。相依：T104a（`anydoc.server.limits`；`ANYDOC_MAX_STORAGE_MB` 預設 10 GiB、`ANYDOC_MAX_SESSIONS` 預設 1000、`ANYDOC_RATE_LIMIT` 預設 600 次/分、`ANYDOC_RATE_BURST` 預設 120，皆可設 0 停用；錯誤碼 507 `insufficient_storage`、429 `too_many_sessions`/`rate_limited`）
  - [x] **T104c API 驗證**：選用的 API 金鑰（`ANYDOC_API_KEYS`，`Authorization: Bearer` 或 `X-API-Key`），未設定時維持僅綁定 127.0.0.1 的開發模式；健康檢查與 OpenAPI 可設定是否公開；常數時間比對。相依：T104b（`anydoc.server.auth`；金鑰 ≥ 16 字元、只保存 SHA-256 摘要；401 `unauthorized`；`ANYDOC_PUBLIC_HEALTH`/`ANYDOC_PUBLIC_DOCS` 預設 true；`anydoc serve` 綁定非 loopback 介面需金鑰或 `--allow-unauthenticated`）
- [x] **T105 多部件轉換輸出**：`/docs/{id}/convert` 支援 `pages=`/`sheet=` 選擇與「全部」輸出（PDF→每頁影像、XLSX→每工作表 CSV）打包為 ZIP；目前只輸出第一頁/第一個工作表。相依：T102（由 T102 執行時新增）（`Converter.part_func` 單部件轉換；`pages=`/`sheet=`（可用工作表名稱）/`frames=`（動畫影格）接受 `all`、`1-3,5`、`4-`、`-2`，多部件回傳 ZIP（`X-Conversion-Archive: zip`），單部件回傳目標格式；上限 1000 部件；錯誤碼 400 `invalid_part_selection`；`/conversions` 新增 `part_param`；POST 僅接受單一部件）
- [x] **T106 PPTX 進階編輯操作**：將 T072–T073 既有 API 開放為編輯端點操作——表格（新增、儲存格/資料、列欄增刪、合併、格式）、圖表（新增、選項、資料更新）、投影片版面配置與背景、佈景主題色彩/字型、投影片尺寸。相依：T103d, T072, T073（由 T103d 執行時新增；工作量過大，由 T106a 執行時拆為 T106a–T106c）
  - [x] **T106a PPTX 表格編輯操作**：`add_table`、`set_table_cell`、`set_table_data`、`insert/delete_table_row`、`insert/delete_table_column`、`set_table_column_width`、`set_table_row_height`、`merge/unmerge_table_cells`、`format_table_cells`、`set_table_options`。相依：T103d, T072（13 種操作，PPTX 共 29 種；表格上限 `MAX_PPTX_TABLE_ROWS`=1000、`MAX_PPTX_TABLE_COLS`=100、`MAX_PPTX_TABLE_CELLS`=10,000，新增與擴張（插入列欄、`resize`）前先檢查；單一操作儲存格文字合計 ≤ 100,000 字元）
  - [x] **T106b PPTX 圖表編輯操作**：`add_chart`（類型、類別、數列）、`set_chart_options`（標題、圖例、資料標籤、座標軸、色彩）、`update_chart_data`，並限制數列/類別數量。相依：T106a, T072（3 種操作，PPTX 共 32 種；8 種圖表類型、堆疊/百分比堆疊；散佈圖以 `points` [x, y] 傳入、其他類型以 `categories`＋`values`；上限 `MAX_PPTX_CHART_SERIES`=100、`MAX_PPTX_CHART_CATEGORIES`=1000、`MAX_PPTX_CHART_POINTS`=10,000；數值須為有限數字（拒絕布林、字串、NaN/Inf），標題/數列名稱/類別不得含 XML 控制字元）
  - [x] **T106c PPTX 版面配置、背景、佈景主題與投影片尺寸操作**：`set_slide_layout`、`rename_layout`、`remove_unused_layouts`、`set_background`、`set_master_text_style`、`set_theme_colors`、`set_theme_fonts`、`set_slide_size`（`apply_theme` 需跨工作階段來源，比照 PDF `merge` 解析）。相依：T106b, T073（9 種操作含 `apply_theme`，PPTX 共 41 種；`set_background` 的 `"none"` 只用於投影片/版面配置；`set_slide_size` 接受 16:9/4:3/16:10/A4 或寬高 1–56 英吋，預設等比縮放圖形；`apply_theme` 的 `document` 為另一個 PPTX 工作階段 id，不存在回 404、非 PPTX 回 400）
- [x] **T107 DXF 圖元查詢端點＋標註編輯操作**：`GET /docs/{id}/entities`（依版面/圖塊/圖層/類型篩選，回傳 handle 與幾何，分頁）、`/layers`、`/blocks`，讓 API 客戶端不必下載檔案即可取得編輯所需的 handle；並將 T085 既有標註 API（線性/對齊/半徑/直徑標註新增、覆寫文字、重算、刪除）開放為編輯操作。相依：T103e, T085（由 T103e 執行時新增；工作量過大，由 T107a 執行時拆為 T107a–T107b）
  - [x] **T107a DXF 圖元/圖層/圖塊查詢端點**：`GET /docs/{id}/entities`（`layout`/`block`/`layer`/`type` 篩選、`offset`/`limit` 分頁，回傳 handle、共同屬性與幾何）、`GET /entities/{handle}`、`/layers`（狀態＋各圖層圖元數、目前圖層）、`/blocks`（屬性定義、參照數）。相依：T103e（`anydoc.server.drawings`；每頁上限 `MAX_ENTITY_PAGE`=1000、預設 100，類型篩選上限 32 種；不存在的版面/圖塊/圖元回 404 `item_not_found`，非圖面格式回 400 `operation_not_supported`，DWG 經 DXF 轉換讀取、轉換器缺少回 501）
  - [x] **T107b DXF 標註編輯操作**：將 T085 標註 API（線性/對齊/半徑/直徑標註新增、覆寫文字、重算、刪除）開放為編輯操作，並於查詢端點回傳標註量測值。相依：T107a, T085（7 種操作：`add_linear_dimension`（`base` 或 `distance` 擇一，`angle` 可為角度或 horizontal/vertical）、`add_aligned_dimension`、`add_radius_dimension`/`add_diameter_dimension`（`center`+`radius` 或 CIRCLE/ARC `entity`）、`set_dimension_text`（`text` 必填，`null` 還原量測值、單一空白隱藏）、`update_dimensions`（未指定 handle 時重繪版面所有未鎖定標註）、`delete_dimensions`（連同幾何圖塊，全部檢查後才刪除）；DXF 共 34 種；樣式覆寫 `text_height`/`arrow_size`/`decimals` 0–8/`decimal_separator`；鎖定圖層的標註拒絕修改；DIMENSION 圖元的查詢 `geometry` 含 `kind`/`measurement`/`text`/`override`/`style`/`points`/`angle`）
- [x] **T108 反向代理信任設定**：`ANYDOC_TRUSTED_PROXIES`（IP/CIDR 清單），僅來自受信任代理的連線才採用 `X-Forwarded-For`/`Forwarded` 的用戶端 IP，供速率限制與日誌使用（部署於 Docker/反向代理後時避免所有用戶端共用一個 bucket）。相依：T104b（由 T104b 執行時新增）（`anydoc.server.proxy`；`ProxyHeadersMiddleware` 位於最外層，原地改寫 `scope["client"]`（埠 0）並保留 `scope["anydoc.peer"]`；鏈由右往左略過受信任節點，`Forwarded` 優先於 `X-Forwarded-For`；`anydoc serve` 關閉 Uvicorn 內建 `proxy_headers`）
- [x] **T109 CORS 設定**：`ANYDOC_CORS_ORIGINS`（允許來源清單，預設不開放跨來源），預檢 `OPTIONS` 不需 API 金鑰、允許 `Authorization`/`X-API-Key` 標頭，供前端（T110）以不同來源開發/部署時使用。相依：T104c（由 T104c 執行時新增）（`anydoc.server.cors`；來源正規化為 `scheme://host[:port]`，`*` 不可混用；`ANYDOC_CORS_MAX_AGE` 預設 600、上限 86400；CORS 層位於代理之內、速率限制與驗證之外，401/429 帶 CORS 標頭並公開 `WWW-Authenticate`/`Retry-After`/`X-*` 回應標頭；`anydoc serve --cors-origin` 可重複）

## Phase 5 — Web 前端

- [x] **T110 前端骨架**：Vite + TypeScript，檔案上傳、檔案清單、格式路由；Playwright 設定。相依：T100（`web/`：Vanilla TS + Vite 8、TypeScript 7；hash 路由 `#/`、`#/docs/<id>`、`#/docs/<id>/<view>`，未指定檢視時依格式導向 8 種檢視（pdf/spreadsheet/document/presentation/cad/image/text/viewer，尚未實作者顯示佔位與對應工作編號）；API 基底 `<meta name="anydoc-api-base">` → `VITE_ANYDOC_API_BASE` → `/api`（dev/preview 代理到 `ANYDOC_API_URL`）；API 金鑰存 sessionStorage 以 `X-API-Key` 送出；Vitest 單元測試＋Playwright E2E（同時啟動 `anydoc serve` 與 Vite），`tests/e2e/test_web.py` 由 pytest 執行，缺 npm 或 `node_modules` 時 skip）
- [x] **T111 通用檢視器**：分頁渲染影像、縮放、頁面縮圖列、文字搜尋。相依：T110, T101（`web/src/views/viewer.ts`＋純邏輯 `web/src/viewer-model.ts`；`viewer`/`image`/`text` 三種檢視共用，純文字檢視預設開啟文字窗格；影像以 `fetch` 取 Blob（帶 `X-API-Key`）經 object URL 顯示，最近 12 張快取、離開時釋放，相同請求去重；縮放 25%–400%（9 級、`+`/`-` 鍵、符合寬度、100%），100% = 最長邊 800 CSS px，請求解析度依 devicePixelRatio（上限 3）以 256px 級距取整、上限 4096，小於請求尺寸的原圖維持原尺寸；縮圖 160px、IntersectionObserver 延遲載入、單頁時隱藏；方向鍵/PageUp/PageDown/Home/End 換頁；搜尋載入 `/text` 前 2,000,000 字，不分大小寫、查詢中的空白可跨行、最多標示 1000 筆；渲染失敗（如缺 LibreOffice 501）時顯示錯誤並改開文字窗格；限制：搜尋結果無法對應頁碼（見 T119）、頁碼不寫入網址）
- [x] **T112 PDF 編輯介面**：頁面拖曳排序、旋轉、刪除、合併、註解。相依：T111, T103（工作量過大，由 T112a 執行時拆為 T112a–T112b）
  - [x] **T112a 頁面操作與復原**：頁面格線（縮圖逐一渲染）、點選/Ctrl/Shift 多選、拖曳排序、前移/後移、左右旋轉、刪除（不可刪除全部頁面）、復原/重做（伺服器版本歷史）與鍵盤快捷鍵。相依：T111, T103a（`web/src/views/pdf-editor.ts`＋純邏輯 `web/src/pdf-editor-model.ts`；每個動作即一次 `POST /edit`（`reorder_pages`/`rotate_pages`/`delete_pages`），完成後重新讀取 `/render` 與 `/history`；拖曳以 HTML5 DnD，游標在縮圖左/右半決定放在前/後；快捷鍵 Ctrl+Z/Ctrl+Y/Ctrl+Shift+Z、Ctrl+A、Esc、Delete、Alt+←/→、←/→（Shift 範圍）；復原/重做按鈕提示下一步的操作名稱；縮圖渲染一次只送一個請求（見 T202））
  - [x] **T112b 合併與註解**：合併其他 PDF 工作階段（從文件清單選擇或上傳後附加，`merge`）、插入空白頁，以及在頁面上點選/框選位置新增螢光標記、文字註解、矩形與印章（`add_highlight`/`add_text_annotation`/`add_rectangle`/`add_stamp`，畫面座標換算 PDF 點座標）、移除註解。相依：T112a（工具列新增「＋ 空白頁」「合併…」「註解…」「移除註解」；合併面板列出其他 PDF 工作階段（勾選順序即附加順序），可直接上傳 PDF 後自動勾選，非 PDF 會提示；空白頁插在第一個選取頁之前、未選取時加在最後；選取單頁按「註解…」或雙擊縮圖開啟 900px 放大頁面，工具：螢光標記、文字（點一下＝便利貼、拖曳＝文字方塊）、矩形、印章（APPROVED/DRAFT/CONFIDENTIAL/REVIEWED/REJECTED），可選顏色，點一下時使用工具的預設框大小；`/parts` 的 PDF 頁面新增 `rotation` 與 `box`（CropBox，未旋轉使用者空間），前端依此把畫面座標換算為 PDF 點座標，0/90/180/270° 皆以 PDFium 實際渲染驗證；移除註解作用於選取的頁面）
- [x] **T113 試算表介面**：格線、儲存格編輯、公式列、工作表分頁。相依：T110, T103（工作量過大，由 T113a、T113b 執行時拆為 T113a–T113c；T113c 執行時再拆出 T113d，T113d 執行時再拆出 T113e、T113f，T113f 執行時再拆出 T113g）
  - [x] **T113a 格線、公式列、儲存格編輯與工作表分頁**：伺服器新增 `GET /docs/{id}/sheets`（工作表、使用範圍、合併範圍、欄寬/列高/隱藏列欄/凍結窗格）與 `GET /docs/{id}/cells?sheet=&range=`（範圍內非空儲存格的值、公式、型別與基本樣式）；前端試算表檢視：虛擬化格線（欄列標題、欄寬）、工作表分頁、名稱方塊、公式列、輸入/F2/雙擊編輯、Delete 清除、鍵盤與滑鼠選取、復原/重做。相依：T110, T103c（`anydoc.server.sheets`；支援 XLSX、XLS（經 XLSX 轉換）、ODS、CSV/TSV（單一工作表 `Sheet1`，第一列為標題列），只有 XLSX `editable`；`sheet` 可為名稱或 0 起算索引（名稱優先），`range` 預設 `A1:Z100`、上限 100,000 格（`MAX_CELL_WINDOW`），無效範圍 400、工作表不存在 404 `item_not_found`、非試算表 400 `operation_not_supported`；沒有快取值的公式（如剛以 `/edit` 寫入）以內建引擎計算；前端 `web/src/views/spreadsheet.ts`＋純邏輯 `web/src/spreadsheet-model.ts`，列高固定 24px 只渲染可見列，每 100 列一次 `/cells`，格線至少 100 列 × 26 欄、隨使用範圍與作用儲存格擴大（最多 256 欄）；輸入轉換：`=` 開頭為公式、數字（含千分位、百分比）、TRUE/FALSE、`'` 前綴為文字；寫入以 `set_cell`、範圍清除以 `clear_range`；隱藏工作表不顯示分頁；中文 IME 輸入在格線上開始組字時開啟空白編輯器（亦可 F2 或公式列輸入））
  - [x] **T113b 工作表管理、整欄整列選取、格式工具列與欄寬**：新增、重新命名、刪除、移動、複製工作表；點標題選取整欄/整列；格式工具列（粗體、斜體、填滿色、數值格式、對齊）；拖曳調整欄寬。相依：T113a（分頁右側「＋」與「⋯」選單、分頁按右鍵開啟同一選單、雙擊分頁就地改名；名稱規則與伺服器一致（31 字元、禁用字元、不分大小寫重複），移動會略過隱藏工作表，僅剩一張可見工作表時不可刪除；復原/重做後依名稱跟隨目前工作表。`SheetSelection.span` 表示整欄/整列（`B:D`、`2:4`，名稱方塊亦可輸入），標題可拖曳與 Shift 延伸，Ctrl+A/左上角選取使用範圍；Ctrl+B/Ctrl+I；拖曳欄界改欄寬，選取多欄時一併套用（最多 100 欄）；編輯中的儲存格會與格式變更合併為同一復原步驟。伺服器：`/cells` 新增 `styles=true`（回傳有格式的空白儲存格，型別 `blank`）與 `horizontal`。同時修正本功能依賴的既有缺陷：`rename_sheet` 改名為數字開頭、含單引號或形似儲存格的名稱時公式未正確加引號；調整或隱藏共用 `<col min max>` 中的單一欄會寫出重疊的 `<col>`；資料區塊載入時編輯框失去焦點而提前提交未打完的文字。限制：整欄/整列格式只套用到使用範圍）
  - [x] **T113c 插入/刪除列欄時調整所有參照（伺服器）**：`insert_rows`/`delete_rows`/`insert_cols`/`delete_cols` 需比照 Excel 調整公式參照、具名範圍、欄寬/列高、隱藏狀態等，否則會無聲改變計算結果；為 T113d 開放介面的前置條件。相依：T113b（由 T113b 執行時拆出）（`anydoc.formats.xlsx.structure.shift_cells`；涵蓋所有工作表的公式（含陣列公式與運算列表）、具名範圍、合併範圍、列高/欄寬/隱藏、凍結窗格、條件式格式、資料驗證、自動篩選與排序、表格（欄名與結構化參照）、圖表資料來源（含圖表工作表）與圖表/圖片位置、列印範圍/標題/分頁、超連結、樞紐分析位置與來源、分析藍本；被刪除的參照變成 `#REF!`；會切斷陣列公式/樞紐分析表、刪除表格標題列或全部資料列、把內容推出工作表邊界的操作回 400 `invalid_operation` 且不變更檔案；`INDIRECT` 等字串內的位址、外部活頁簿與跨多表 3D 參照不調整；新插入的列欄為空白，不沿用上方/左側的格式）
  - [x] **T113d 插入/刪除列欄與合併儲存格介面**：前端插入/刪除列欄（標題右鍵選單；顯示伺服器拒絕的原因）；合併儲存格顯示與合併/取消合併。相依：T113c（由 T113c 執行時拆出；T113d 執行時再拆出 T113e、T113f）（標題或儲存格按右鍵（或鍵盤選單鍵）開啟選單，插入/刪除的數量等於選取的列/欄數，超過單一操作上限時自動分批；工具列「合併」按鈕：選取範圍碰到合併儲存格時為取消合併，否則合併，會捨棄其他值時提示；合併儲存格以 rowspan/colspan 顯示（跨虛擬化邊界時裁切並載入左上角的值），選取、方向鍵與編輯視為單一儲存格，整欄/整列選取不擴張。伺服器：修正 `clear_range` 遇到合併儲存格時的未處理錯誤；`set_cell`/`set_range` 寫入被合併覆蓋的儲存格回 400。限制：整欄/整列不可直接合併；伺服器拒絕原因為英文訊息）
  - [x] **T113e 凍結窗格、隱藏列欄與列高**：依 `/sheets` 的 `freeze_panes`、`hidden_rows`/`hidden_columns`、`row_heights` 顯示格線（列虛擬化改為支援不等高列），並可凍結/取消凍結、隱藏/取消隱藏、拖曳列高。相依：T113d（由 T113d 執行時拆出）（純邏輯 `web/src/spreadsheet-axis.ts` 的 `Axis`：只記錄與預設不同的列/欄，支援不等高、隱藏與二分搜尋定位，方向鍵與 Page 鍵略過隱藏列欄；列高 15 點 = 24px，拖曳列標題下緣調整（選取多列一併套用，最多 100 列）；標題右鍵選單「隱藏」與「取消隱藏」（選取範圍內或緊鄰的隱藏列欄皆可還原，一次最多隱藏 10,000 列，不可隱藏全部欄），隱藏處以雙線標記，名稱方塊前往隱藏儲存格時於公式列編輯；工具列「凍結 ▾」：凍結於選取處、首列、首欄、取消；凍結的列欄以 sticky 固定，合併儲存格跨越凍結線時分段顯示同一段文字，凍結範圍超出畫面時不固定並在狀態列提示。伺服器：`layout()` 的 `freeze_panes` 改由分割位置推算（捲動後存檔的檔案原本會讀錯）、重複凍結/取消凍結不再留下無效的 `<selection>`、隱藏/取消隱藏保留欄寬與共用 `<col>`（原本改成 13，且一次隱藏到 XFD 需 26 秒）、取消隱藏時還原大小為 0 的列欄。限制：`sheetFormatPr` 的預設列高/欄寬與全部隱藏（`zeroHeight`）未反映）
  - [x] **T113f 儲存格複製/貼上**：剪貼簿 TSV ↔ `set_range`（Ctrl+C/V，含引號與換行、公式、與合併儲存格重疊時的處理）。相依：T113d（由 T113d 執行時拆出；Ctrl+X 於 T113f 執行時拆為 T113g）（純邏輯 `web/src/spreadsheet-clipboard.ts`；複製的文字為顯示值，可貼到其他試算表程式，外部文字依輸入規則轉為數字/公式/布林；同文件內貼上保留公式（相對參照隨位置調整、超出工作表變成 `#REF!`）、日期與看似公式的文字，貼到另一份文件則為計算結果；選取範圍為來源的整數倍時重複填滿；整欄/整列複製到使用範圍為止；單獨選取的合併儲存格視為一格，內容會落在被合併覆蓋的儲存格時拒絕並說明；一次最多 100,000 格，一次貼上為一個復原步驟；尚未載入的列先向伺服器讀取再寫入剪貼簿，瀏覽器不允許時提示再按一次 Ctrl+C；唯讀格式只能複製。伺服器：`set_range` 新增 `source` 與 `{"type": "text"|"date", "value"}` 值，寫入空值到被合併覆蓋的儲存格不再是錯誤；修正以文字儲存的 `=…` 被內建公式引擎當成公式計算。限制：不帶入格式與合併（日期套用預設日期格式），見 T113h）
  - [x] **T113g 剪下並移動儲存格**：Ctrl+X/V；伺服器新增 `move_range`，比照 Excel 搬移值與格式，並讓所有工作表的公式、具名範圍、圖表等對來源儲存格的參照跟著移動（沿用 `structure` 的走訪），被覆蓋的儲存格之參照變成 `#REF!`；可跨工作表。相依：T113f（由 T113f 執行時拆出）（`anydoc.formats.xlsx.move.move_cells`；編輯操作 `move_range`：`sheet`、`range`（可為整欄 `A:B`、整列 `1:2`）、`top_left`、`to_sheet`，一次最多 100,000 格。值、格式、註解、超連結、合併儲存格、表格、樞紐分析表、條件式格式與資料驗證（必要時拆分範圍）隨之移動；公式、具名範圍、圖表與樞紐分析來源、列印範圍、分析藍本、超連結等參照跟著更新，移到其他工作表時自動加上工作表名稱；被移動的公式仍指向原來的儲存格；被覆蓋的儲存格、表格之參照變成 `#REF!`（超連結保留位址）。範圍的整個邊緣沿同方向往外移時範圍隨之擴大，其餘部分重疊的範圍不變。會拆開合併儲存格/陣列公式/樞紐分析表、更動表格標題或合計列、或放不下的移動回 400 且不變更檔案。前端：Ctrl+X 以斜線標示來源並於狀態列提示，Ctrl+V 移動為一個復原步驟，可切換工作表後貼上；Esc、複製或其他編輯會取消剪下（之後貼上視同複製），移動後再次貼上只插入文字，伺服器拒絕時可改貼他處。限制：圖表/圖片不隨儲存格移動、整欄/整列移動不含欄寬/列高、篩選條件在移動時清除且不能移到其他工作表、公式使用的工作表範圍名稱若在目的工作表有同名者會改用該名稱）
  - [x] **T113h 貼上時帶入格式**：同文件內貼上一併複製字型、填滿、對齊、數值格式與合併儲存格，並提供「只貼上值」。相依：T113f（由 T113f 執行時新增）
- [ ] **T122 套用介面設計規範**：依 `docs/05-DESIGN.md`（A 製圖桌，使用者 2027-01-02 選定）改版現有前端；只改外觀與版面，功能與 `data-testid` 不變，既有測試不得弱化。相依：T113（使用者選定設計後新增，排在 T114 之前，讓後續編輯介面直接採用新版面）
  - [ ] **T122a 設計變數、外框與首頁**：CSS 變數（淺色/深色）、`web/src/icons.ts`、共用按鈕/欄位/屬性面板元件、導覽列、頁首（檔名、格式與大小、版本、下載）、首頁上傳區與文件表格、窄螢幕版面；附三種大小與深色主題截圖供使用者確認。相依：T113
  - [ ] **T122b 試算表改版**：格式工具移入右側屬性面板，公式列與工作表分頁定位，格線填滿可用高度，選取與標題反白樣式。相依：T122a
  - [ ] **T122c PDF 編輯與檢視器改版**：左側縮圖、中央單頁大圖直接註解、右側屬性面板；保留多選、拖曳排序與鍵盤操作；檢視器採相同外框。相依：T122a
- [ ] **T114 文書編輯介面**：段落/格式編輯、尋找取代；版面依 `docs/05-DESIGN.md` §4（大綱、頁面、屬性面板）。相依：T110, T103, T122a
- [ ] **T115 簡報介面**：投影片列、投影片編輯、放映模式；版面依 `docs/05-DESIGN.md` §4。相依：T110, T103, T122a
- [ ] **T116 CAD 檢視器**：SVG 平移縮放、圖層面板、量測工具；版面依 `docs/05-DESIGN.md` §4。相依：T110, T101, T083, T122a
- [ ] **T117 轉換介面**：選擇目標格式、批次轉換下載 ZIP。相依：T110, T102, T122a
- [ ] **T118 前端 CI 與覆蓋率**：Vitest 覆蓋率（`@vitest/coverage-v8`，門檻 ≥ 85%）、前端 lint/格式檢查（MIT 授權工具），並納入測試報告產生腳本的摘要。相依：T110（由 T110 執行時新增）
- [ ] **T119 頁面定位文字搜尋**：伺服器新增 `GET /docs/{id}/search?q=`（或 `/text?part=`），回傳每筆結果所在的頁/投影片/工作表與前後文（PDF 逐頁文字、Office 經 PDF 轉檔、其他格式視為單一部件），檢視器搜尋結果可跳到對應頁並在縮圖標示命中頁。相依：T111（由 T111 執行時新增）
- [ ] **T120 註解清單與逐一刪除**：伺服器新增列出註解（`GET /docs/{id}/annotations`，沿用 `list_annotations`）與依頁/索引刪除單一註解的編輯操作；PDF 編輯器註解面板在放大頁面上標示既有註解、點選後可刪除或修改文字；`remove_annotations` 後清除不再被參照的註解物件以免檔案殘留。相依：T112b（由 T112b 執行時新增）
- [ ] **T121 選擇性貼上**：只貼上格式、轉置；貼上時一併複製條件式格式、資料驗證、註解與超連結（比照 Excel，T113h 只帶入儲存格樣式與合併儲存格），並可選擇保留來源欄寬。相依：T113h（由 T113h 執行時新增）

## Phase 6 — 進階與交付

- [ ] **T090 全文搜尋**：資料夾索引（SQLite FTS5），CLI `anydoc search`。相依：T030
- [ ] **T091 文件比較**：文字 diff（DOCX/PDF/TXT）、XLSX 儲存格 diff、PPTX 投影片 diff，輸出 HTML 報告。相依：T030, T013, T014
- [ ] **T092 CAD 圖面比較**：新增/刪除/修改圖元標示。相依：T082
- [ ] **T093 批次管線**：YAML 定義步驟（轉換、浮水印、合併、OCR…），CLI `anydoc run pipeline.yaml`，支援資料夾監看。相依：T031, T040
- [ ] **T094 PDF 數位簽章驗證**。相依：T040
- [ ] **T095 Docker 映像**：含 LibreOffice、Tesseract（chi_tra）、LibreDWG；docker compose 啟動 API + 前端。相依：T100, T110
- [ ] **T096 效能與大型檔案**：串流讀取、10 萬列 CSV/XLSX、500 頁 PDF 基準測試。相依：T030
- [ ] **T097 使用者文件**：使用手冊、API 文件、CLI 範例。相依：T117
