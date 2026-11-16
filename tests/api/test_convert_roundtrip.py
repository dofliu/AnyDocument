"""Integration tests (T102): convert every sample to its targets through the API.

For each sample the advertised conversion targets are fetched; every available target
that does not need LibreOffice is downloaded and checked to be a valid document of the
target format (detected from content and reopened with its handler). Office samples
are converted to PDF through LibreOffice when it is installed. One target per sample
is also opened as a new session and viewed.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import anydoc
from anydoc.core.detect import detect
from anydoc.external import is_available
from tests.fixtures.generate import SAMPLES

# Text formats whose content alone cannot tell them apart from plain text.
_TEXTUAL = {"markdown": {"markdown", "txt"}, "tsv": {"tsv", "csv", "txt"}, "csv": {"csv", "txt"}}


def _check_output(path: Path, fmt: str) -> None:
    detected = detect(path).format
    assert detected in _TEXTUAL.get(fmt, {fmt}), f"{path.name}: {detected} != {fmt}"
    doc = anydoc.open(path)
    try:
        doc.text()
    finally:
        doc.close()


@pytest.mark.parametrize("sample_id", sorted(SAMPLES))
def test_convert_every_sample(
    client: TestClient, sample: Callable[[str], Path], tmp_path: Path, sample_id: str
) -> None:
    source = sample(sample_id)
    uploaded = client.post("/docs", files={"file": (f"樣本-{source.name}", source.read_bytes())})
    assert uploaded.status_code == 201, uploaded.text
    doc_id = uploaded.json()["id"]

    listing = client.get(f"/docs/{doc_id}/conversions")
    assert listing.status_code == 200, listing.text
    targets = listing.json()["targets"]
    has_lo = is_available("libreoffice")
    for target in targets:
        uses_lo = any("libreoffice" in step for step in target["steps"])
        assert target["available"] == (has_lo or not uses_lo)
        if not target["available"] or (uses_lo and target["format"] != "pdf"):
            continue
        response = client.get(target["url"])
        assert response.status_code == 200, f"{target['format']}: {response.text}"
        assert response.headers["x-converted-format"] == target["format"]
        assert response.headers["x-conversion-steps"] == ", ".join(target["steps"])
        out = tmp_path / f"out.{target['extension']}"
        out.write_bytes(response.content)
        _check_output(out, target["format"])

    # Uncompressed bitmaps of a page would exceed the test upload limit.
    cheap = [
        t
        for t in targets
        if t["available"]
        and not t["steps"][0].endswith("(libreoffice)")
        and t["format"] not in ("bmp", "tiff")
    ]
    if cheap:
        created = client.post(cheap[0]["url"])
        assert created.status_code == 201, created.text
        new = created.json()
        assert new["filename"] == f"樣本-{source.stem}.{cheap[0]['extension']}"
        info = client.get(f"/docs/{new['id']}/info")
        assert info.status_code == 200, info.text
