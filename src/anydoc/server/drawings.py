"""Read-only queries of a stored drawing: entities, layers and blocks.

These functions back the drawing endpoints of the API (``/docs/{id}/entities``,
``/entities/{handle}``, ``/layers`` and ``/blocks``). They let an API client find the
handles that DXF edit operations need without downloading the file. They work on plain
paths so they can be used and tested without the web framework.

DWG sessions are read through their DXF conversion (needs ODA File Converter or
LibreDWG); other formats are refused with :class:`OperationNotSupportedError`.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anydoc
from anydoc.core.errors import AnyDocError, OperationNotSupportedError
from anydoc.formats.dxf import DxfDocument
from anydoc.server.views import _open_drawing

__all__ = [
    "DRAWING_FORMATS",
    "MAX_ENTITY_PAGE",
    "MAX_ENTITY_TYPES",
    "BlockList",
    "DrawingItemNotFoundError",
    "EntityPage",
    "LayerList",
    "drawing_blocks",
    "drawing_entity",
    "drawing_entities",
    "drawing_layers",
    "parse_entity_types",
]

DRAWING_FORMATS = ("dxf", "dwg")
"""Formats whose entities, layers and blocks can be queried."""

DEFAULT_ENTITY_PAGE = 100
"""Number of entities returned when no ``limit`` is given."""

MAX_ENTITY_PAGE = 1000
"""Largest number of entities returned by one query."""

MAX_ENTITY_TYPES = 32
"""Largest number of DXF types in one ``types`` filter."""

_TYPE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_COMMON_KEYS = ("handle", "type", "layer", "layout", "color", "true_color", "linetype")
_DIMENSION_KEYS = ("kind", "measurement", "text", "override", "style", "points", "angle")


class DrawingItemNotFoundError(AnyDocError):
    """Raised when a drawing has no layout, block or entity with the requested name/handle."""

    def __init__(self, kind: str, name: str) -> None:
        self.kind = kind
        self.name = name
        super().__init__(f"No such {kind}: {name}")


@dataclass(frozen=True)
class EntityPage:
    """A window of the entities matching a query, in drawing order."""

    space: str
    """``layout`` or ``block``: what ``name`` refers to."""
    name: str
    total: int
    offset: int
    limit: int
    entities: list[dict[str, Any]] = field(default_factory=list)

    @property
    def truncated(self) -> bool:
        """Whether more matching entities follow this window."""
        return self.offset + len(self.entities) < self.total


@dataclass(frozen=True)
class LayerList:
    """The layers of a drawing with their entity counts and the current layer."""

    current: str
    layers: list[dict[str, Any]]


@dataclass(frozen=True)
class BlockList:
    """The user block definitions of a drawing."""

    blocks: list[dict[str, Any]]


def parse_entity_types(values: Iterable[str] | str | None) -> list[str] | None:
    """Normalise a DXF type filter: comma-separated and/or repeated values, upper-cased.

    Returns ``None`` (no filter) when nothing is given. Raises ``ValueError`` for an
    invalid name or more than :data:`MAX_ENTITY_TYPES` types.
    """
    if values is None:
        return None
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for value in values:
        for raw in value.split(","):
            name = raw.strip()
            if not name:
                continue
            if _TYPE_RE.fullmatch(name) is None:
                raise ValueError(f"Invalid entity type: {name!r}")
            upper = name.upper()
            if upper not in out:
                out.append(upper)
    if not out:
        return None
    if len(out) > MAX_ENTITY_TYPES:
        raise ValueError(f"At most {MAX_ENTITY_TYPES} entity types can be given")
    return out


class _Drawing:
    """Context manager opening a stored DXF/DWG and yielding its DXF document."""

    def __init__(self, path: Path, format_id: str) -> None:
        if format_id not in DRAWING_FORMATS:
            raise OperationNotSupportedError(
                f"{format_id} is not a drawing: entities, layers and blocks are only "
                f"available for {', '.join(DRAWING_FORMATS)}"
            )
        self._path = path

    def __enter__(self) -> DxfDocument:
        self._doc = anydoc.open(self._path)
        try:
            return _open_drawing(self._doc)
        except BaseException:
            self._doc.close()
            raise

    def __exit__(self, *_: object) -> None:
        self._doc.close()


def _entity_dict(drawing: DxfDocument, handle: str) -> dict[str, Any]:
    data = drawing.entity(handle).to_dict()
    out = {key: data[key] for key in _COMMON_KEYS}
    geometry = {key: value for key, value in data.items() if key not in _COMMON_KEYS}
    if out["type"] == "DIMENSION":
        info = drawing.dimension(handle).to_dict()
        geometry.update({key: info[key] for key in _DIMENSION_KEYS})
    out["geometry"] = geometry
    return out


def drawing_entities(
    path: Path,
    format_id: str,
    *,
    layout: str | None = None,
    block: str | None = None,
    layer: str | None = None,
    types: Collection[str] | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> EntityPage:
    """Return a window of the entities of a layout (default ``Model``) or a block.

    Args:
        path: The drawing.
        format_id: Its format id (``dxf`` or ``dwg``).
        layout: Layout name (case-sensitive, as listed by ``/parts``); default ``Model``.
        block: Block definition name; exclusive with ``layout``.
        layer: Only entities on this layer (case-insensitive).
        types: Only these DXF types (e.g. ``LINE``); see :func:`parse_entity_types`.
        offset: Number of matching entities to skip.
        limit: Largest number of entities to return (1-:data:`MAX_ENTITY_PAGE`).

    Every entity has ``handle``, ``type``, ``layer``, ``layout`` (owning layout or block),
    ``color`` (ACI, 256 = BYLAYER), ``true_color``, ``linetype`` and ``geometry``
    (type-specific, e.g. ``start``/``end`` for a LINE; empty for other types). A
    DIMENSION's geometry holds its ``kind``, ``measurement`` (drawing units, or degrees
    for angular dimensions), displayed ``text``, text ``override``, dimension ``style``,
    definition ``points`` and the ``angle`` of a linear dimension.

    Raises:
        DrawingItemNotFoundError: if the layout or block does not exist.
        OperationNotSupportedError: if the document is not a drawing.
        ExternalToolMissingError: for a DWG when no DWG converter is installed.
        ValueError: for invalid arguments.
    """
    if layout is not None and block is not None:
        raise ValueError("Give either layout or block, not both")
    if offset < 0:
        raise ValueError("offset must not be negative")
    size = DEFAULT_ENTITY_PAGE if limit is None else limit
    if not 1 <= size <= MAX_ENTITY_PAGE:
        raise ValueError(f"limit must be 1-{MAX_ENTITY_PAGE}")
    wanted = parse_entity_types(types)
    space, name = ("block", block) if block is not None else ("layout", layout or "Model")
    with _Drawing(path, format_id) as drawing:
        try:
            if block is not None:
                handles = drawing.select(block=block, layer=layer, types=wanted)
            else:
                handles = drawing.select(name, layer=layer, types=wanted)
        except KeyError:
            raise DrawingItemNotFoundError(space, name) from None
        window = handles[offset : offset + size]
        entities = [_entity_dict(drawing, handle) for handle in window]
    return EntityPage(space, name, len(handles), offset, size, entities)


def drawing_entity(path: Path, format_id: str, handle: str) -> dict[str, Any]:
    """Return one entity (any layout or block) by handle, shaped like :func:`drawing_entities`.

    Raises:
        DrawingItemNotFoundError: if no graphical entity has the handle.
        OperationNotSupportedError: if the document is not a drawing.
        ExternalToolMissingError: for a DWG when no DWG converter is installed.
    """
    with _Drawing(path, format_id) as drawing:
        try:
            return _entity_dict(drawing, handle)
        except KeyError:
            raise DrawingItemNotFoundError("entity", handle) from None


def drawing_layers(path: Path, format_id: str) -> LayerList:
    """Return every layer (table order) with its state and entity count, and the current layer.

    ``entity_count`` counts the entities on the layer in all layouts and blocks.

    Raises:
        OperationNotSupportedError: if the document is not a drawing.
        ExternalToolMissingError: for a DWG when no DWG converter is installed.
    """
    with _Drawing(path, format_id) as drawing:
        usage = {name.lower(): count for name, count in drawing.layer_usage().items()}
        layers = [
            {
                "name": info.name,
                "color": info.color,
                "true_color": info.true_color,
                "linetype": info.linetype,
                "on": info.on,
                "frozen": info.frozen,
                "locked": info.locked,
                "entity_count": usage.get(info.name.lower(), 0),
            }
            for info in drawing.layers()
        ]
        return LayerList(drawing.current_layer, layers)


def drawing_blocks(path: Path, format_id: str) -> BlockList:
    """Return the user block definitions with attribute definitions and reference counts.

    Raises:
        OperationNotSupportedError: if the document is not a drawing.
        ExternalToolMissingError: for a DWG when no DWG converter is installed.
    """
    with _Drawing(path, format_id) as drawing:
        return BlockList([detail.to_dict() for detail in drawing.block_details()])
