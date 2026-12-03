"""Core abstractions: document model and error hierarchy."""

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
from anydoc.core.model import Capability, Document, Metadata, Part

__all__ = [
    "AnyDocError",
    "Capability",
    "CorruptFileError",
    "Document",
    "ExternalToolMissingError",
    "FormatMismatchError",
    "MacroRejectedError",
    "Metadata",
    "OperationNotSupportedError",
    "Part",
    "SecurityLimitError",
    "UnsupportedFormatError",
    "ZipBombError",
]
