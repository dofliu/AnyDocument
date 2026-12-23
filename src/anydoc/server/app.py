"""FastAPI application of the AnyDocument API service.

The skeleton offers a health check, document upload (size-limited), session storage
with a TTL, listing, download and deletion, plus the viewing endpoints (document
information, parts, text and rendered images) and format conversion. Interactive API
documentation lives under ``/api/docs`` because ``/docs`` is the document collection.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import math
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from anydoc import __version__
from anydoc.core.convert import ConversionPathError
from anydoc.core.errors import (
    AnyDocError,
    CorruptFileError,
    ExternalToolMissingError,
    FormatMismatchError,
    MacroRejectedError,
    OperationNotSupportedError,
    SecurityLimitError,
    UnsupportedFormatError,
    ZipBombError,
)
from anydoc.core.registry import registry
from anydoc.server.auth import ApiKeyAuthenticator, ApiKeyMiddleware
from anydoc.server.conversions import (
    PART_PARAMS,
    ConvertedFile,
    InvalidPartSelectionError,
    UnknownTargetError,
    conversion_targets,
    convert_document,
)
from anydoc.server.cors import cors_middleware_options
from anydoc.server.drawings import (
    MAX_ENTITY_PAGE,
    MAX_ENTITY_TYPES,
    DrawingItemNotFoundError,
    drawing_blocks,
    drawing_entities,
    drawing_entity,
    drawing_layers,
)
from anydoc.server.edits import (
    MAX_OPERATIONS,
    DocumentEditor,
    EditHistory,
    EditResult,
    HistoryEntry,
    InvalidOperationError,
    NothingToRedoError,
    NothingToUndoError,
    editable_formats,
    operation_specs,
)
from anydoc.server.limits import RateLimiter, RateLimitMiddleware
from anydoc.server.proxy import ProxyHeadersMiddleware
from anydoc.server.settings import ServerSettings
from anydoc.server.sheets import SheetNotFoundError, sheet_cells, workbook_sheets
from anydoc.server.store import (
    DocumentRecord,
    SessionLimitError,
    SessionNotFoundError,
    SessionStore,
    StorageFullError,
)
from anydoc.server.views import (
    PartNotFoundError,
    document_info,
    document_parts,
    document_text,
    render_etag,
    render_info,
    render_part,
)

__all__ = ["create_app"]

_Message = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]

# Room for multipart boundaries and part headers on top of the file itself.
_MULTIPART_OVERHEAD = 64 * 1024

_ERROR_STATUS: tuple[tuple[type[AnyDocError], int, str], ...] = (
    (SessionNotFoundError, 404, "not_found"),
    (StorageFullError, 507, "insufficient_storage"),
    (SessionLimitError, 429, "too_many_sessions"),
    (PartNotFoundError, 404, "part_not_found"),
    (DrawingItemNotFoundError, 404, "item_not_found"),
    (SheetNotFoundError, 404, "item_not_found"),
    (UnknownTargetError, 400, "unknown_target"),
    (InvalidPartSelectionError, 400, "invalid_part_selection"),
    (InvalidOperationError, 400, "invalid_operation"),
    (NothingToUndoError, 409, "nothing_to_undo"),
    (NothingToRedoError, 409, "nothing_to_redo"),
    (ConversionPathError, 422, "no_conversion_path"),
    (FormatMismatchError, 415, "format_mismatch"),
    (UnsupportedFormatError, 415, "unsupported_format"),
    (CorruptFileError, 422, "corrupt_file"),
    (ExternalToolMissingError, 501, "external_tool_missing"),
    (ZipBombError, 413, "zip_bomb"),
    (MacroRejectedError, 422, "macros_not_allowed"),
    (SecurityLimitError, 413, "too_large"),
    (OperationNotSupportedError, 400, "operation_not_supported"),
)
_HTTP_CODES = {
    400: "bad_request",
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    415: "unsupported_format",
    422: "validation_error",
    429: "rate_limited",
    507: "insufficient_storage",
}
_UNLIMITED_PATHS = ("/health",)
_HEALTH_PATHS = ("/health",)
_DOC_PATHS = ("/openapi.json", "/api/docs", "/api/docs/oauth2-redirect", "/api/redoc")
_SECURITY_SCHEMES: dict[str, Any] = {
    "bearerAuth": {"type": "http", "scheme": "bearer", "description": "API key as bearer token"},
    "apiKeyHeader": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
}


class HealthResponse(BaseModel):
    """Liveness information of the service."""

    status: str = Field(examples=["ok"])
    version: str
    documents: int = Field(description="Number of live document sessions.")
    max_upload_bytes: int
    session_ttl_seconds: float
    storage_bytes: int = Field(
        description="Bytes stored by all sessions (uploads, edit snapshots, caches)."
    )
    max_storage_bytes: int = Field(description="Storage quota in bytes (0 = unlimited).")
    max_documents: int = Field(description="Largest number of live sessions (0 = unlimited).")
    rate_limit_per_minute: float = Field(
        description="Sustained requests per minute per client IP (0 = not limited)."
    )
    rate_limit_burst: int = Field(description="Requests a client may send at once.")
    auth_required: bool = Field(
        default=False, description="Whether requests must carry an API key."
    )


class FormatInfo(BaseModel):
    """A supported document format."""

    format: str
    extensions: list[str]
    mime_types: list[str]
    capabilities: list[str]


class DocumentInfo(BaseModel):
    """An uploaded document session."""

    id: str
    filename: str
    format: str
    mime: str
    size: int = Field(description="Size in bytes.")
    created: str = Field(description="Upload time (ISO 8601, UTC).")
    accessed: str = Field(description="Last access time (ISO 8601, UTC).")
    expires: str = Field(description="Expiry time; renewed on each access.")
    macros_removed: list[str] = Field(
        default_factory=list, description="Macro parts removed from the upload."
    )
    macros: list[str] = Field(
        default_factory=list,
        description="Macro content still present (not removable, or kept by policy).",
    )
    download_url: str


class MetadataInfo(BaseModel):
    """Format-independent metadata read from the document itself."""

    format: str
    mime: str
    title: str | None = None
    author: str | None = None
    created: str | None = Field(default=None, description="ISO 8601 creation time.")
    modified: str | None = Field(default=None, description="ISO 8601 modification time.")
    page_count: int | None = None
    extra: dict[str, Any] = Field(
        default_factory=dict, description="Format-specific details (sheets, layers, ...)."
    )


class RenderOptions(BaseModel):
    """How a document can be rendered through ``/docs/{id}/render/{part}``."""

    unit: str = Field(description="What a render index addresses: page, layout, frame, ...")
    formats: list[str] = Field(description="Available image formats.")


class DocumentDetails(BaseModel):
    """Session data of a document together with what its handler reads from it."""

    id: str
    filename: str
    format: str
    mime: str
    size: int = Field(description="Size in bytes.")
    metadata: MetadataInfo
    part_count: int = Field(description="Number of structural parts (see ``/parts``).")
    capabilities: list[str]
    render: RenderOptions
    parts_url: str
    text_url: str
    render_url: str


class PartInfo(BaseModel):
    """A page, sheet, slide, layout, frame, ... of a document."""

    kind: str
    index: int
    name: str | None = None
    size: list[float] | None = Field(
        default=None, description="Width and height in the part's native unit."
    )
    rotation: int | None = Field(
        default=None, description="PDF pages: display rotation in degrees clockwise."
    )
    box: list[float] | None = Field(
        default=None,
        description="PDF pages: the visible region (x0, y0, x1, y1) in unrotated points.",
    )


class PartList(BaseModel):
    """The structural parts of a document."""

    id: str
    format: str
    count: int
    parts: list[PartInfo]


class TextResponse(BaseModel):
    """A window of the document text (offsets and lengths count characters)."""

    id: str
    format: str
    text: str
    offset: int
    length: int
    total: int = Field(description="Length of the whole text.")
    truncated: bool = Field(description="Whether text remains after this window.")


class RenderList(BaseModel):
    """The renderable units of a document."""

    id: str
    format: str
    unit: str
    count: int
    formats: list[str]
    urls: list[str] = Field(description="Render URL of every unit, in order.")


class EntityItem(BaseModel):
    """A drawing entity with its common properties and type-specific geometry."""

    handle: str = Field(description="Entity handle, as used by the DXF edit operations.")
    type: str = Field(description="DXF type, e.g. `LINE`.")
    layer: str
    layout: str = Field(description="Name of the layout or block that owns the entity.")
    color: int = Field(description="ACI colour index (256 = BYLAYER, 0 = BYBLOCK).")
    true_color: str | None = Field(default=None, description="`#RRGGBB` when set.")
    linetype: str
    geometry: dict[str, Any] = Field(
        description=(
            "Type-specific geometry: `start`/`end` (LINE), `center`/`radius` (CIRCLE, ARC "
            "with angles), `points` [x, y, bulge]/`closed` (LWPOLYLINE), `text`/`insert`/"
            "`height`/`rotation` (TEXT, MTEXT with `width`), `kind`/`measurement`/`text`/"
            "`override`/`style`/`points`/`angle` (DIMENSION); empty for other types."
        )
    )


class EntityList(BaseModel):
    """A window of the entities of a layout or block, in drawing order."""

    id: str
    format: str
    space: Literal["layout", "block"]
    name: str = Field(description="The layout or block that was queried.")
    total: int = Field(description="Number of entities matching the filters.")
    offset: int
    count: int
    truncated: bool = Field(description="Whether more matching entities follow.")
    entities: list[EntityItem]


class LayerItem(BaseModel):
    """A drawing layer with its state and the number of entities on it."""

    name: str
    color: int = Field(description="ACI colour index (1-255).")
    true_color: str | None = None
    linetype: str
    on: bool
    frozen: bool
    locked: bool
    entity_count: int = Field(description="Entities on the layer in all layouts and blocks.")


class LayerList(BaseModel):
    """The layers of a drawing."""

    id: str
    format: str
    current: str = Field(description="The current layer (`$CLAYER`).")
    count: int
    layers: list[LayerItem]


class AttdefItem(BaseModel):
    """An attribute definition of a block."""

    tag: str
    default: str
    prompt: str
    insert: list[float]
    height: float
    rotation: float
    invisible: bool
    constant: bool
    layer: str
    handle: str


class BlockItem(BaseModel):
    """A user block definition."""

    name: str
    base_point: list[float]
    entity_count: int
    entity_counts: dict[str, int] = Field(description="Entities of the block by DXF type.")
    attdefs: list[AttdefItem]
    references: int = Field(description="Number of INSERT entities referring to the block.")
    description: str = ""


class BlockList(BaseModel):
    """The user block definitions of a drawing."""

    id: str
    format: str
    count: int
    blocks: list[BlockItem]


class SheetItem(BaseModel):
    """A worksheet with its used range and (XLSX/XLS) layout."""

    index: int
    name: str
    state: str = Field(description="`visible`, `hidden` or `veryHidden`.")
    dimensions: str | None = Field(description="Used range such as `A1:E4`; null if empty.")
    rows: int = Field(description="Last used row (0 if empty).")
    columns: int = Field(description="Last used column (0 if empty).")
    merged: list[str] = Field(default_factory=list, description="Merged ranges.")
    column_widths: dict[str, float] = Field(
        default_factory=dict, description="Column letter to width in characters."
    )
    row_heights: dict[str, float] = Field(
        default_factory=dict, description="Row number to height in points."
    )
    hidden_rows: list[int] = Field(default_factory=list)
    hidden_columns: list[str] = Field(default_factory=list)
    freeze_panes: str | None = Field(None, description="Top-left unfrozen cell, e.g. `B2`.")


class SheetList(BaseModel):
    """The sheets of a spreadsheet."""

    id: str
    format: str
    editable: bool = Field(description="Whether the cells can be changed with `/edit`.")
    count: int
    sheets: list[SheetItem]


class CellItem(BaseModel):
    """A non-empty cell (or, with `styles=true`, an empty cell that has formatting)."""

    coordinate: str
    row: int
    column: int
    value: str | float | bool | None = Field(
        description="Value (formula result for formulas; dates as ISO 8601 text)."
    )
    type: str = Field(
        description="`string`, `number`, `boolean`, `date`, `formula`, `error` or `blank`."
    )
    formula: str | None = Field(None, description="Formula text (with `=`) or null.")
    number_format: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    fill_color: str | None = Field(None, description="Solid fill as ARGB hex.")
    horizontal: str | None = Field(None, description="Horizontal alignment, if set.")


class CellList(BaseModel):
    """The non-empty cells of a range of one sheet."""

    id: str
    format: str
    sheet: int = Field(description="0-based index of the sheet.")
    name: str = Field(description="Name of the sheet.")
    range: str = Field(description="The queried range, e.g. `A1:Z100`.")
    count: int
    cells: list[CellItem]


class ConversionTargetInfo(BaseModel):
    """A format the document can be converted to."""

    format: str
    extension: str
    media_type: str
    steps: list[str] = Field(description="Converters applied, in order.")
    available: bool = Field(description="Whether every external tool needed is installed.")
    requires: list[str] = Field(description="Missing external tools (empty when available).")
    single_part: str | None = Field(
        default=None,
        description=(
            "`page` or `sheet` when only the first page/sheet is converted "
            "(the rest of a longer document is left out); null when everything is."
        ),
    )
    part_param: str | None = Field(
        default=None,
        description=(
            "Query parameter of `/convert` that selects other parts (`pages`, `sheet`, "
            "`frames`; e.g. `pages=all` gives every page as a ZIP); null when not applicable."
        ),
    )
    url: str = Field(description="Conversion URL (`GET` downloads, `POST` opens a session).")


class ConversionList(BaseModel):
    """The conversion targets of a document, cheapest first."""

    id: str
    format: str
    count: int
    targets: list[ConversionTargetInfo]


class OperationInfo(BaseModel):
    """An edit operation the document's format supports."""

    op: str
    description: str
    params: dict[str, Any] = Field(description="JSON schema of the operation parameters.")


class OperationList(BaseModel):
    """The edit operations available for a document."""

    id: str
    format: str
    editable: bool
    count: int
    operations: list[OperationInfo]


class EditOperation(BaseModel):
    """One edit step: an operation name and its parameters."""

    op: str = Field(min_length=1, max_length=64, examples=["rotate_pages"])
    params: dict[str, Any] = Field(default_factory=dict, examples=[{"angle": 90, "pages": [0]}])


class EditRequest(BaseModel):
    """Operations applied in order as one undoable step (all or nothing)."""

    operations: list[EditOperation] = Field(min_length=1, max_length=MAX_OPERATIONS)


class VersionInfo(BaseModel):
    """A version reachable with undo or redo."""

    version: int
    operations: list[str] = Field(description="Operations between this and the next version.")
    time: str = Field(description="When the snapshot was taken (ISO 8601, UTC).")
    size: int


class HistoryInfo(BaseModel):
    """The edit history of a document."""

    id: str
    version: int = Field(description="Current version (0 = as uploaded).")
    can_undo: bool
    can_redo: bool
    undo: list[VersionInfo] = Field(description="Earlier versions, most recent last.")
    redo: list[VersionInfo] = Field(description="Undone versions, next redo last.")


class EditResponse(BaseModel):
    """The document after an edit, undo or redo."""

    id: str
    version: int
    size: int
    operations: list[str] = Field(description="Operations applied (or reverted).")
    can_undo: bool
    can_redo: bool
    download_url: str


class ErrorDetail(BaseModel):
    """Machine-readable error code and human-readable message."""

    code: str
    message: str


class ErrorResponse(BaseModel):
    """Envelope of every error response."""

    error: ErrorDetail


class _BodyTooLargeError(Exception):
    """The request body grew beyond the allowed size while being received."""


def _limited_receive(receive: _Receive, limit: int) -> _Receive:
    """Wrap an ASGI ``receive`` so that reading more than ``limit`` body bytes fails."""
    received = 0

    async def wrapper() -> _Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit:
                raise _BodyTooLargeError
        return message

    return wrapper


def _get_record(request: Request, doc_id: str) -> DocumentRecord:
    store: SessionStore = request.app.state.store
    return store.get(doc_id)


_RecordDep = Annotated[DocumentRecord, Depends(_get_record)]
_TargetQuery = Annotated[
    str,
    Query(
        alias="to",
        min_length=1,
        max_length=32,
        description="Target format id or file extension (e.g. `pdf`, `md`, `jpg`).",
    ),
]


_SELECTION_RULES = "`all`, 1-based numbers and ranges separated by commas (`2`, `1-3,5`, `4-`)"
_PagesQuery = Annotated[
    str | None,
    Query(
        min_length=1,
        max_length=256,
        description=f"Pages to convert for page targets (PDF → image): {_SELECTION_RULES}.",
    ),
]
_SheetQuery = Annotated[
    str | None,
    Query(
        min_length=1,
        max_length=256,
        description=(
            f"Sheets to convert for sheet targets (XLSX → CSV/TSV): {_SELECTION_RULES}, "
            "or a sheet name."
        ),
    ),
]
_FramesQuery = Annotated[
    str | None,
    Query(
        min_length=1,
        max_length=256,
        description=(
            f"Frames to convert for single-frame image targets (GIF → PNG): {_SELECTION_RULES}."
        ),
    ),
]


def _part_selection(
    pages: str | None, sheet: str | None, frames: str | None
) -> tuple[str | None, str | None]:
    """Return the (selection, unit) given by the mutually exclusive selection parameters."""
    given = [
        (value, unit)
        for value, unit in ((pages, "page"), (sheet, "sheet"), (frames, "frame"))
        if value is not None
    ]
    if len(given) > 1:
        raise InvalidPartSelectionError("Give only one of pages=, sheet= and frames=")
    return given[0] if given else (None, None)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status_code)


def _document_info(record: DocumentRecord) -> DocumentInfo:
    return DocumentInfo(**record.to_dict(), download_url=f"/docs/{record.id}/download")


def _version_info(entry: HistoryEntry) -> VersionInfo:
    stamp = datetime.fromtimestamp(entry.time, UTC).isoformat().replace("+00:00", "Z")
    return VersionInfo(
        version=entry.version,
        operations=list(entry.operations),
        time=stamp,
        size=entry.size,
    )


def _history_info(doc_id: str, history: EditHistory) -> HistoryInfo:
    return HistoryInfo(
        id=doc_id,
        version=history.version,
        can_undo=history.can_undo,
        can_redo=history.can_redo,
        undo=[_version_info(e) for e in history.undo],
        redo=[_version_info(e) for e in history.redo],
    )


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


_UPLOAD_SCHEMA: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "The document to upload.",
                        }
                    },
                }
            }
        },
    }
}


def create_app(
    settings: ServerSettings | None = None,
    *,
    store: SessionStore | None = None,
    rate_limiter: RateLimiter | None = None,
    authenticator: ApiKeyAuthenticator | None = None,
) -> FastAPI:
    """Create the AnyDocument API application.

    Args:
        settings: Server settings; defaults to :meth:`ServerSettings.from_env`.
        store: Session store to use instead of one built from ``settings`` (the
            caller keeps ownership: it is not closed when the application stops);
            its own storage quota and session limit apply.
        rate_limiter: Per-client rate limiter to use instead of one built from
            ``settings.rate_limit``/``rate_burst``.
        authenticator: API key checker to use instead of one built from
            ``settings.api_keys``.

    The store is available as ``app.state.store``, the settings as
    ``app.state.settings``, the rate limiter (``None`` when disabled) as
    ``app.state.rate_limiter`` and the API key checker (``None`` when
    authentication is off) as ``app.state.authenticator`` and the trusted proxy
    checker (``None`` when ``settings.trusted_proxies`` is empty) as
    ``app.state.trusted_proxies``.

    With ``settings.cors_origins`` browser pages of those origins may call the API;
    CORS preflight requests are answered before authentication and rate limiting.

    Connections from trusted proxies are identified by their forwarded client
    address (``Forwarded``/``X-Forwarded-For``). Requests are rate limited before
    they are authenticated, so guessing keys counts against the client's rate limit.
    """
    cfg = settings or ServerSettings.from_env()
    owns_store = store is None
    sessions = (
        SessionStore(
            cfg.storage_dir,
            ttl=cfg.session_ttl,
            max_bytes=cfg.max_upload_bytes,
            policy=cfg.upload_policy(),
            max_storage_bytes=cfg.max_storage_bytes,
            max_sessions=cfg.max_sessions,
        )
        if store is None
        else store
    )
    limiter = rate_limiter
    if limiter is None and cfg.rate_limit > 0:
        limiter = RateLimiter(cfg.rate_limit / 60.0, cfg.rate_burst)
    auth = authenticator if authenticator is not None else cfg.authenticator()
    proxies = cfg.proxies()
    public_paths: tuple[str, ...] = ()
    if cfg.public_health:
        public_paths += _HEALTH_PATHS
    if cfg.public_docs:
        public_paths += _DOC_PATHS
    max_bytes = min(cfg.max_upload_bytes, sessions.max_bytes)

    async def _sweep() -> None:
        while True:
            await asyncio.sleep(cfg.cleanup_interval)
            await run_in_threadpool(sessions.purge_expired)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        registry.load_entry_points()
        await run_in_threadpool(sessions.purge_expired)
        task = asyncio.create_task(_sweep()) if cfg.cleanup_interval > 0 else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if owns_store:
                sessions.close()

    app = FastAPI(
        title="AnyDocument API",
        version=__version__,
        description="Universal document viewer, converter and editor service.",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.store = sessions
    app.state.rate_limiter = limiter
    app.state.authenticator = auth
    app.state.trusted_proxies = proxies
    # Middleware added last runs first: rate limiting wraps authentication.
    if auth is not None:
        app.add_middleware(ApiKeyMiddleware, authenticator=auth, public=public_paths)
    if limiter is not None:
        app.add_middleware(RateLimitMiddleware, limiter=limiter, exempt=_UNLIMITED_PATHS)
    # CORS wraps rate limiting and authentication: preflights are answered without a
    # key, and 401/429 errors carry CORS headers so browser clients can read them.
    if cfg.cors_origins:
        app.add_middleware(
            CORSMiddleware, **cors_middleware_options(cfg.cors_origins, cfg.cors_max_age)
        )
    # Outermost: every later middleware (and the server's access log) sees the
    # forwarded client address of connections from trusted proxies.
    if proxies is not None:
        app.add_middleware(ProxyHeadersMiddleware, proxies=proxies)

    @app.exception_handler(AnyDocError)
    async def _anydoc_error(_: Request, exc: AnyDocError) -> JSONResponse:
        for kind, status_code, code in _ERROR_STATUS:
            if isinstance(exc, kind):
                response = _error(status_code, code, str(exc))
                if isinstance(exc, SessionLimitError) and exc.retry_after is not None:
                    response.headers["Retry-After"] = str(max(1, math.ceil(exc.retry_after)))
                return response
        return _error(500, "internal_error", str(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        response = _error(exc.status_code, code, str(exc.detail))
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
            for err in exc.errors()
        )
        return _error(422, "validation_error", problems)

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    def health() -> HealthResponse:
        """Report that the service is alive, with its version, limits and usage.

        Never rate limited, so monitoring keeps working while clients are throttled.
        """
        usage = sessions.usage()
        return HealthResponse(
            status="ok",
            version=__version__,
            documents=usage.documents,
            max_upload_bytes=max_bytes,
            session_ttl_seconds=sessions.ttl,
            storage_bytes=usage.bytes,
            max_storage_bytes=sessions.max_storage_bytes,
            max_documents=sessions.max_sessions,
            rate_limit_per_minute=0.0 if limiter is None else limiter.rate * 60.0,
            rate_limit_burst=0 if limiter is None else limiter.burst,
            auth_required=auth is not None,
        )

    @app.get("/formats", response_model=list[FormatInfo], tags=["service"])
    def formats() -> list[FormatInfo]:
        """List the supported formats and their capabilities."""
        return [
            FormatInfo(
                format=h.format_id,
                extensions=list(h.extensions),
                mime_types=list(h.mime_types),
                capabilities=sorted(str(c) for c in h.capabilities),
            )
            for h in registry.all()
        ]

    @app.post(
        "/docs",
        response_model=DocumentInfo,
        status_code=201,
        tags=["documents"],
        responses=_errors(400, 413, 415, 422, 429, 507),
        openapi_extra=_UPLOAD_SCHEMA,
    )
    async def upload(request: Request, response: Response) -> DocumentInfo:
        """Upload a document (multipart field ``file``) and open a session for it.

        The format is detected from the content. Uploads larger than the configured
        limit (413 ``too_large``) or ZIP bombs (413 ``zip_bomb``) are rejected; so are
        empty or unrecognised files (415 ``unsupported_format``) and files whose name
        or declared MIME type contradicts the content (415 ``format_mismatch``).
        Macros are stripped (``macros_removed``) or, with the ``reject`` policy,
        refused (422 ``macros_not_allowed``). When the storage quota is used up the
        upload fails with 507 ``insufficient_storage``; when the session limit is
        reached, with 429 ``too_many_sessions`` (``Retry-After`` tells when the
        earliest session expires).
        """
        too_large = HTTPException(
            413,
            f"Upload exceeds the size limit of {max_bytes} bytes",
        )
        body_limit = max_bytes + _MULTIPART_OVERHEAD
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > body_limit:
            raise too_large
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise HTTPException(400, "Expected a multipart/form-data body with a 'file'")
        limited = Request(request.scope, _limited_receive(request.receive, body_limit))
        try:
            form = await limited.form(max_files=1, max_fields=16)
        except _BodyTooLargeError:
            raise too_large from None
        try:
            upload_file = form.get("file")
            if not isinstance(upload_file, UploadFile):
                raise HTTPException(400, "Missing multipart field 'file'")
            record = await run_in_threadpool(
                functools.partial(
                    sessions.create,
                    upload_file.filename,
                    upload_file.file,
                    content_type=upload_file.content_type,
                )
            )
        finally:
            await form.close()
        response.headers["Location"] = f"/docs/{record.id}"
        return _document_info(record)

    @app.get("/docs", response_model=list[DocumentInfo], tags=["documents"])
    def list_documents() -> list[DocumentInfo]:
        """List the live document sessions, oldest first (does not renew them)."""
        return [_document_info(record) for record in sessions.all()]

    @app.get(
        "/docs/{doc_id}", response_model=DocumentInfo, tags=["documents"], responses=_errors(404)
    )
    def get_document(record: _RecordDep) -> DocumentInfo:
        """Return a document session and renew its expiry."""
        return _document_info(record)

    @app.get(
        "/docs/{doc_id}/download",
        response_class=FileResponse,
        tags=["documents"],
        responses={
            200: {"content": {"application/octet-stream": {}}, "description": "The document."},
            **_errors(404),
        },
    )
    def download(record: _RecordDep) -> FileResponse:
        """Download the document under its original file name."""
        return FileResponse(
            record.path,
            media_type=record.mime or "application/octet-stream",
            filename=record.filename,
        )

    @app.get(
        "/docs/{doc_id}/info",
        response_model=DocumentDetails,
        tags=["viewing"],
        responses=_errors(404, 415, 422),
    )
    def info(record: _RecordDep) -> DocumentDetails:
        """Return the document's metadata, part count, capabilities and render options."""
        base = f"/docs/{record.id}"
        return DocumentDetails(
            id=record.id,
            filename=record.filename,
            format=record.format,
            mime=record.mime,
            size=record.size,
            parts_url=f"{base}/parts",
            text_url=f"{base}/text",
            render_url=f"{base}/render",
            **document_info(record.path, record.format),
        )

    @app.get(
        "/docs/{doc_id}/parts",
        response_model=PartList,
        # PDF-only fields (rotation, box) are left out for other formats.
        response_model_exclude_unset=True,
        tags=["viewing"],
        responses=_errors(404, 415, 422),
    )
    def parts(record: _RecordDep) -> PartList:
        """List the structural parts: pages, sheets, slides, layouts, frames, ..."""
        items = [PartInfo(**part) for part in document_parts(record.path)]
        return PartList(id=record.id, format=record.format, count=len(items), parts=items)

    @app.get(
        "/docs/{doc_id}/text",
        response_model=TextResponse,
        tags=["viewing"],
        responses={
            200: {"content": {"text/plain": {}}, "description": "The text (JSON or plain)."},
            **_errors(404, 415, 422),
        },
    )
    def text(
        record: _RecordDep,
        offset: Annotated[int, Query(ge=0, description="First character to return.")] = 0,
        limit: Annotated[
            int | None, Query(ge=1, description="Largest number of characters to return.")
        ] = None,
        output: Annotated[
            Literal["json", "plain"],
            Query(alias="format", description="`json` (default) or `plain` (text/plain)."),
        ] = "json",
    ) -> Response:
        """Return the document text in reading order, optionally a character window."""
        window = document_text(record.path, offset=offset, limit=limit)
        if output == "plain":
            return PlainTextResponse(
                window.text,
                headers={
                    "X-Text-Offset": str(window.offset),
                    "X-Text-Total": str(window.total),
                    "X-Text-Truncated": str(window.truncated).lower(),
                },
            )
        payload = TextResponse(
            id=record.id,
            format=record.format,
            text=window.text,
            offset=window.offset,
            length=window.length,
            total=window.total,
            truncated=window.truncated,
        )
        return JSONResponse(payload.model_dump())

    @app.get(
        "/docs/{doc_id}/render",
        response_model=RenderList,
        tags=["viewing"],
        responses=_errors(404, 415, 422, 501),
    )
    def render_index(record: _RecordDep) -> RenderList:
        """List what can be rendered: unit kind, count, formats and one URL per unit.

        Office/ODF/RTF documents are converted to PDF on first use (needs LibreOffice;
        the rendition is cached for the session), so the first call may take a while.
        """
        details = render_info(record.path, record.format)
        return RenderList(
            id=record.id,
            format=record.format,
            unit=details.unit,
            count=details.count,
            formats=list(details.formats),
            urls=[f"/docs/{record.id}/render/{n}" for n in range(details.count)],
        )

    @app.get(
        "/docs/{doc_id}/render/{part}",
        response_class=Response,
        tags=["viewing"],
        responses={
            200: {
                "content": {
                    "image/png": {},
                    "image/jpeg": {},
                    "image/webp": {},
                    "image/svg+xml": {},
                },
                "description": "The rendered image.",
            },
            304: {"description": "The cached image is still current (`If-None-Match`)."},
            **_errors(400, 404, 415, 422, 501),
        },
    )
    def render(
        request: Request,
        record: _RecordDep,
        part: int,
        output: Annotated[
            Literal["png", "jpeg", "jpg", "webp", "svg"],
            Query(alias="format", description="Image format; `svg` only for SVG/DXF/DWG."),
        ] = "png",
        size: Annotated[
            int, Query(ge=16, le=4096, description="Longest side of a raster image (px).")
        ] = 1024,
    ) -> Response:
        """Render one page, slide, layout or frame (0-based) as PNG/JPEG/WebP or SVG."""
        etag = render_etag(record.path, part, output, size)
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
            # Uploaded SVG is untrusted: never let it run scripts when opened directly.
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        }
        candidates = {
            tag.strip().removeprefix("W/")
            for tag in request.headers.get("if-none-match", "").split(",")
        }
        if etag in candidates:
            return Response(status_code=304, headers=headers)
        image = render_part(record.path, record.format, part, fmt=output, size=size)
        return Response(image.data, media_type=image.media_type, headers=headers)

    @app.get(
        "/docs/{doc_id}/entities",
        response_model=EntityList,
        tags=["drawing"],
        responses=_errors(400, 404, 422, 501),
    )
    def entities(
        record: _RecordDep,
        layout: Annotated[
            str | None,
            Query(
                min_length=1,
                max_length=255,
                description="Layout name as listed by `/parts` (default `Model`).",
            ),
        ] = None,
        block: Annotated[
            str | None,
            Query(
                min_length=1,
                max_length=255,
                description="Block definition name (instead of a layout).",
            ),
        ] = None,
        layer: Annotated[
            str | None,
            Query(min_length=1, max_length=255, description="Only this layer (any case)."),
        ] = None,
        entity_type: Annotated[
            list[str] | None,
            Query(
                alias="type",
                max_length=MAX_ENTITY_TYPES,
                description="DXF types, repeated or comma-separated (e.g. `LINE,CIRCLE`).",
            ),
        ] = None,
        offset: Annotated[int, Query(ge=0, description="Matching entities to skip.")] = 0,
        limit: Annotated[
            int, Query(ge=1, le=MAX_ENTITY_PAGE, description="Largest number to return.")
        ] = 100,
    ) -> EntityList:
        """List the entities of a DXF/DWG layout or block with handles and geometry.

        Use the handles in the DXF edit operations. Results are paged with
        `offset`/`limit`; `total` counts every entity matching the filters.
        """
        try:
            page = drawing_entities(
                record.path,
                record.format,
                layout=layout,
                block=block,
                layer=layer,
                types=entity_type,
                offset=offset,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return EntityList(
            id=record.id,
            format=record.format,
            space="block" if page.space == "block" else "layout",
            name=page.name,
            total=page.total,
            offset=page.offset,
            count=len(page.entities),
            truncated=page.truncated,
            entities=[EntityItem(**item) for item in page.entities],
        )

    @app.get(
        "/docs/{doc_id}/entities/{handle}",
        response_model=EntityItem,
        tags=["drawing"],
        responses=_errors(400, 404, 501),
    )
    def entity(record: _RecordDep, handle: str) -> EntityItem:
        """Return one DXF/DWG entity (in any layout or block) by handle."""
        if not 1 <= len(handle) <= 16 or not all(c in "0123456789abcdefABCDEF" for c in handle):
            raise HTTPException(400, f"Invalid entity handle: {handle!r}")
        return EntityItem(**drawing_entity(record.path, record.format, handle))

    @app.get(
        "/docs/{doc_id}/layers",
        response_model=LayerList,
        tags=["drawing"],
        responses=_errors(400, 404, 501),
    )
    def layers(record: _RecordDep) -> LayerList:
        """List the layers of a DXF/DWG drawing with their state and entity counts."""
        found = drawing_layers(record.path, record.format)
        return LayerList(
            id=record.id,
            format=record.format,
            current=found.current,
            count=len(found.layers),
            layers=[LayerItem(**item) for item in found.layers],
        )

    @app.get(
        "/docs/{doc_id}/blocks",
        response_model=BlockList,
        tags=["drawing"],
        responses=_errors(400, 404, 501),
    )
    def blocks(record: _RecordDep) -> BlockList:
        """List the user block definitions of a DXF/DWG drawing."""
        found = drawing_blocks(record.path, record.format)
        return BlockList(
            id=record.id,
            format=record.format,
            count=len(found.blocks),
            blocks=[BlockItem(**item) for item in found.blocks],
        )

    @app.get(
        "/docs/{doc_id}/sheets",
        response_model=SheetList,
        response_model_exclude_unset=True,
        tags=["spreadsheet"],
        responses=_errors(400, 404, 422, 501),
    )
    def sheets(record: _RecordDep) -> SheetList:
        """List the sheets of an XLSX/XLS/ODS/CSV/TSV spreadsheet with used ranges and layout."""
        found = workbook_sheets(record.path, record.format)
        return SheetList(
            id=record.id,
            format=record.format,
            editable=record.format in editable_formats(),
            count=len(found),
            sheets=[SheetItem(**item) for item in found],
        )

    @app.get(
        "/docs/{doc_id}/cells",
        response_model=CellList,
        response_model_exclude_unset=True,
        tags=["spreadsheet"],
        responses=_errors(400, 404, 422, 501),
    )
    def cells(
        record: _RecordDep,
        sheet: Annotated[
            str | None,
            Query(
                min_length=1,
                max_length=255,
                description="Sheet name or 0-based index (default: the first sheet).",
            ),
        ] = None,
        cell_range: Annotated[
            str | None,
            Query(
                alias="range",
                min_length=1,
                max_length=32,
                description="Range such as `A1:Z100` (default); at most 100,000 cells.",
            ),
        ] = None,
        styles: Annotated[
            bool,
            Query(description="Also return empty cells that have formatting (XLSX/XLS)."),
        ] = False,
    ) -> CellList:
        """Return the non-empty cells of a range with values, formulas and basic styles."""
        try:
            window = sheet_cells(record.path, record.format, sheet, cell_range, styles=styles)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return CellList(
            id=record.id,
            format=record.format,
            sheet=window.sheet,
            name=window.name,
            range=window.range,
            count=len(window.cells),
            cells=[CellItem(**item) for item in window.cells],
        )

    @app.get(
        "/docs/{doc_id}/conversions",
        response_model=ConversionList,
        tags=["conversion"],
        responses=_errors(404),
    )
    def conversions(record: _RecordDep) -> ConversionList:
        """List the formats the document can be converted to, cheapest first.

        Targets that need a missing external tool are listed with `available: false`.
        """
        items = [
            ConversionTargetInfo(
                format=t.format,
                extension=t.extension,
                media_type=t.media_type,
                steps=list(t.steps),
                available=t.available,
                requires=list(t.requires),
                single_part=t.single_part or None,
                part_param=PART_PARAMS.get(t.single_part) if t.single_part else None,
                url=f"/docs/{record.id}/convert?to={t.format}",
            )
            for t in conversion_targets(record.format)
        ]
        return ConversionList(id=record.id, format=record.format, count=len(items), targets=items)

    def _conversion_headers(result: ConvertedFile) -> dict[str, str]:
        headers = {
            "X-Converted-Format": result.format,
            "X-Conversion-Steps": ", ".join(result.steps) or "copy",
            "X-Conversion-Cached": str(result.cached).lower(),
            "X-Conversion-Partial": str(result.partial).lower(),
            "X-Content-Type-Options": "nosniff",
        }
        if result.partial or result.parts:
            headers["X-Conversion-Part-Unit"] = result.part_unit
            headers["X-Conversion-Parts-Converted"] = str(len(result.parts) or 1)
            if result.parts_total is not None:
                headers["X-Conversion-Parts-Total"] = str(result.parts_total)
        if result.archive:
            headers["X-Conversion-Archive"] = "zip"
        return headers

    @app.get(
        "/docs/{doc_id}/convert",
        response_class=FileResponse,
        tags=["conversion"],
        responses={
            200: {
                "content": {"application/octet-stream": {}},
                "description": "The converted document, as an attachment.",
            },
            **_errors(400, 404, 415, 422, 501),
        },
    )
    def convert(
        record: _RecordDep,
        target: _TargetQuery,
        pages: _PagesQuery = None,
        sheet: _SheetQuery = None,
        frames: _FramesQuery = None,
    ) -> FileResponse:
        """Convert the document and download the result.

        The cheapest converter chain is used (see `/conversions`); the result is cached
        for the session. Targets that hold a single page, sheet or frame (PDF → image,
        XLSX → CSV/TSV, GIF → PNG) get only the first one by default: the response then
        carries `X-Conversion-Partial: true` with `X-Conversion-Part-Unit` and
        `X-Conversion-Parts-Total`, so a successful download is not the whole document.

        `pages=`, `sheet=` or `frames=` (see `part_param` in `/conversions`) choose the
        parts instead: one part is returned as a file of the target format, several
        (e.g. `pages=all`) as a ZIP archive (`X-Conversion-Archive: zip`) with one file
        per part. `X-Conversion-Parts-Converted` counts the parts converted.
        """
        parts, unit = _part_selection(pages, sheet, frames)
        result = convert_document(
            record.path,
            record.format,
            target,
            filename=record.filename,
            parts=parts,
            part_unit=unit,
        )
        return FileResponse(
            result.path,
            media_type=result.media_type,
            filename=result.filename,
            headers=_conversion_headers(result),
        )

    @app.post(
        "/docs/{doc_id}/convert",
        response_model=DocumentInfo,
        status_code=201,
        tags=["conversion"],
        responses=_errors(400, 404, 413, 415, 422, 429, 501, 507),
    )
    def convert_to_session(
        record: _RecordDep,
        target: _TargetQuery,
        response: Response,
        pages: _PagesQuery = None,
        sheet: _SheetQuery = None,
        frames: _FramesQuery = None,
    ) -> DocumentInfo:
        """Convert the document and open the result as a new document session.

        The new session can be viewed, converted or downloaded like an upload; the
        original session is left unchanged. `pages=`/`sheet=`/`frames=` choose the part
        to convert, but must select exactly one: a ZIP of several parts cannot be opened
        as a session.
        """
        parts, unit = _part_selection(pages, sheet, frames)
        if parts is not None and parts.strip().lower() in ("all", "*"):
            raise InvalidPartSelectionError(
                "A session holds one document: select a single part, or download several with GET"
            )
        result = convert_document(
            record.path,
            record.format,
            target,
            filename=record.filename,
            parts=parts,
            part_unit=unit,
        )
        if result.archive:
            raise InvalidPartSelectionError(
                "A session holds one document: select a single part, or download several with GET"
            )
        with result.path.open("rb") as handle:
            created = sessions.create(result.filename, handle)
        response.headers["Location"] = f"/docs/{created.id}"
        response.headers.update(_conversion_headers(result))
        return _document_info(created)

    def _editor(record: DocumentRecord) -> DocumentEditor:
        return DocumentEditor(
            record.path,
            record.format,
            max_history=cfg.max_history,
            max_bytes=sessions.max_bytes,
        )

    def _edit_response(record: DocumentRecord, result: EditResult) -> EditResponse:
        updated = sessions.refresh(record.id)
        return EditResponse(
            id=record.id,
            version=result.version,
            size=updated.size,
            operations=list(result.operations),
            can_undo=result.history.can_undo,
            can_redo=result.history.can_redo,
            download_url=f"/docs/{record.id}/download",
        )

    def _resolve(other: str) -> tuple[Path, str]:
        found = sessions.get(other)
        return found.path, found.format

    @app.get(
        "/docs/{doc_id}/operations",
        response_model=OperationList,
        tags=["editing"],
        responses=_errors(404),
    )
    def operations(record: _RecordDep) -> OperationList:
        """List the edit operations of the document's format with their parameter schemas.

        Formats that cannot be edited yet return `editable: false` and no operations.
        """
        items = [
            OperationInfo(op=spec.name, description=spec.description, params=spec.schema())
            for spec in operation_specs(record.format)
        ]
        return OperationList(
            id=record.id,
            format=record.format,
            editable=bool(items),
            count=len(items),
            operations=items,
        )

    @app.post(
        "/docs/{doc_id}/edit",
        response_model=EditResponse,
        tags=["editing"],
        responses=_errors(400, 404, 413, 422, 507),
    )
    def edit(record: _RecordDep, body: EditRequest) -> EditResponse:
        """Apply edit operations in order as one undoable step.

        Every operation is validated first; if any fails, the document is left
        unchanged (all or nothing). The previous version is kept for `/undo`.
        See `/operations` for the operations and parameters of the document's format.
        Refused with 507 when the snapshot would not fit in the storage quota.
        """
        sessions.ensure_capacity(record.size)
        result = _editor(record).apply(
            [op.model_dump() for op in body.operations], resolve=_resolve
        )
        return _edit_response(record, result)

    @app.get(
        "/docs/{doc_id}/history",
        response_model=HistoryInfo,
        tags=["editing"],
        responses=_errors(404),
    )
    def history(record: _RecordDep) -> HistoryInfo:
        """Return the current version and the versions reachable with undo and redo."""
        return _history_info(record.id, _editor(record).history())

    @app.post(
        "/docs/{doc_id}/undo",
        response_model=EditResponse,
        tags=["editing"],
        responses=_errors(404, 409),
    )
    def undo(record: _RecordDep) -> EditResponse:
        """Revert the last edit step (409 when there is nothing to undo)."""
        return _edit_response(record, _editor(record).undo())

    @app.post(
        "/docs/{doc_id}/redo",
        response_model=EditResponse,
        tags=["editing"],
        responses=_errors(404, 409),
    )
    def redo(record: _RecordDep) -> EditResponse:
        """Re-apply the last undone step (409 when nothing was undone since the last edit)."""
        return _edit_response(record, _editor(record).redo())

    @app.delete(
        "/docs/{doc_id}",
        status_code=204,
        tags=["documents"],
        responses=_errors(404),
    )
    def delete_document(doc_id: str) -> Response:
        """Close a document session and remove its file."""
        sessions.delete(doc_id)
        return Response(status_code=204)

    if auth is not None:

        def _openapi() -> dict[str, Any]:
            if app.openapi_schema is None:
                schema = get_openapi(
                    title=app.title,
                    version=app.version,
                    description=app.description,
                    routes=app.routes,
                )
                schema.setdefault("components", {})["securitySchemes"] = dict(_SECURITY_SCHEMES)
                schema["security"] = [{name: []} for name in _SECURITY_SCHEMES]
                for path in public_paths:
                    for operation in schema.get("paths", {}).get(path, {}).values():
                        operation["security"] = []
                app.openapi_schema = schema
            return app.openapi_schema

        app.openapi = _openapi  # type: ignore[method-assign]

    return app
