"""Generate versioned .docx files for the benchmark.

We assemble a minimal-but-realistic OOXML package with zipfile, which deflates
parts with zlib (so the deflate streams are reproducible by our matcher -- see
the caveat in FINDINGS). Across versions we mutate word/document.xml the way an
editor would (append paragraphs, edit existing ones) and bump the timestamp in
docProps/core.xml, while styles/theme/rels/media stay constant so they dedupe.
"""

from __future__ import annotations

import io
import random
import struct
import zipfile
import zlib
from pathlib import Path

CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Default Extension="png" ContentType="image/png"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
    '</Types>'
)
RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
    '</Relationships>'
)
DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    '</Relationships>'
)
STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
    '</w:styles>'
)
APP_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
    '<Application>docx-splay-bench</Application><Company>Acme</Company></Properties>'
)

WORDS = ("the quick brown fox jumps over the lazy dog while carefully reviewing "
         "the quarterly financial report and noting several discrepancies that "
         "require immediate attention from the accounting department before close").split()


def _para(rng: random.Random, n_words: int) -> str:
    text = " ".join(rng.choice(WORDS) for _ in range(n_words))
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _document_xml(paragraphs: list[str]) -> str:
    body = "".join(paragraphs)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{body}<w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr></w:body>'
        '</w:document>'
    )


def _core_xml(version: int) -> str:
    ts = f"2026-06-{(version % 28) + 1:02d}T10:00:00Z"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dcterms="http://purl.org/dc/terms/">'
        f'<dcterms:created xsi:type="dcterms:W3CDTF" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">{ts}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">{ts}</dcterms:modified>'
        '</cp:coreProperties>'
    )


def _tiny_png(rng: random.Random) -> bytes:
    # A small deterministic PNG-ish binary blob (constant across versions -> dedupes).
    return b"\x89PNG\r\n\x1a\n" + bytes(random.Random(99).randbytes(2048))


def _assemble(parts: list[tuple[str, bytes, int]]) -> bytes:
    """Build a docx. parts = (arcname, data, compress_type)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for arcname, data, method in parts:
            zi = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = method
            zi.external_attr = 0o600 << 16
            zf.writestr(zi, data)
    return buf.getvalue()


def make_version(version: int, paragraphs: list[str], rng: random.Random) -> bytes:
    parts = [
        ("[Content_Types].xml", CONTENT_TYPES.encode(), zipfile.ZIP_DEFLATED),
        ("_rels/.rels", RELS.encode(), zipfile.ZIP_DEFLATED),
        ("word/document.xml", _document_xml(paragraphs).encode(), zipfile.ZIP_DEFLATED),
        ("word/_rels/document.xml.rels", DOC_RELS.encode(), zipfile.ZIP_DEFLATED),
        ("word/styles.xml", STYLES.encode(), zipfile.ZIP_DEFLATED),
        ("word/media/image1.png", _tiny_png(rng), zipfile.ZIP_STORED),  # exercise STORED
        ("docProps/core.xml", _core_xml(version).encode(), zipfile.ZIP_DEFLATED),
        ("docProps/app.xml", APP_XML.encode(), zipfile.ZIP_DEFLATED),
    ]
    return _assemble(parts)


def generate(workdir, n_versions: int = 12, seed: int = 7,
             start_paras: int = 200, mode: str = "edit") -> list[Path]:
    """Produce n_versions docx files modelling an edited document.

    mode='edit': each version appends a few paragraphs and edits a few existing
    ones -- localized change, the case the scheme targets.
    """
    rng = random.Random(seed)
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    paragraphs = [_para(rng, rng.randint(12, 40)) for _ in range(start_paras)]
    versions = []
    for v in range(1, n_versions + 1):
        if v > 1:
            # Append a few paragraphs ...
            for _ in range(5):
                paragraphs.append(_para(rng, rng.randint(12, 40)))
            # ... and edit a few existing ones in place.
            for _ in range(3):
                idx = rng.randrange(len(paragraphs))
                paragraphs[idx] = _para(rng, rng.randint(12, 40))
        data = make_version(v, paragraphs, rng)
        path = work / f"doc_v{v:03d}.docx"
        path.write_bytes(data)
        versions.append(path)
    return versions
