"""
Turn an uploaded file into plain text.

The first version did ``content.decode("utf-8", errors="ignore")`` on
everything, so a PDF became a few thousand characters of binary noise which
was then chunked and embedded. Each format gets a parser, chosen by extension
and verified against the file's magic bytes - a browser's declared content
type is not evidence.

Parsing happens locally (pypdf, python-docx) rather than through Azure AI
Document Intelligence. For recipe files - short, mostly linear text - local
extraction is adequate and costs nothing per page. Document Intelligence
earns its cost on scanned documents and complex tables; ``PARSERS`` is a
registry so adding it later means adding one entry, not rewriting callers.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Protocol

from config.logger import logger


class UnsupportedFileType(ValueError):
    """Raised for a file we have no parser for. Surfaces as a 415."""


class ParseError(ValueError):
    """Raised when a parser recognised the format but could not read it."""


@dataclass(slots=True)
class ParsedDocument:
    text: str
    page_count: int = 1
    # Set when the parser found a document title in the file's own metadata,
    # which beats guessing from the text.
    metadata_title: str | None = None


class Parser(Protocol):
    def __call__(self, content: bytes) -> ParsedDocument: ...


# --- plain text and markdown ----------------------------------------------


def parse_text(content: bytes) -> ParsedDocument:
    """UTF-8 with a couple of fallbacks.

    ``errors="replace"`` rather than ``"ignore"``: a replacement character is
    visible evidence of a decoding problem, whereas silently dropping bytes
    produces text that looks fine and is subtly wrong.
    """
    # utf-8-sig first: plain "utf-8" decodes a BOM-prefixed file without error
    # and leaves a U+FEFF at the front, which then becomes part of the first
    # recipe title. On a file with no BOM it behaves exactly like "utf-8".
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return ParsedDocument(text=content.decode(encoding))
        except UnicodeDecodeError:
            continue
    logger.warning("Falling back to lossy decode")
    return ParsedDocument(text=content.decode("utf-8", errors="replace"))


# --- PDF -------------------------------------------------------------------


def parse_pdf(content: bytes) -> ParsedDocument:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ParseError("pypdf is not installed; run 'uv sync'") from exc

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            # An empty password unlocks many "protected" PDFs.
            try:
                reader.decrypt("")
            except Exception as exc:
                raise ParseError("PDF is password protected") from exc

        pages = [page.extract_text() or "" for page in reader.pages]
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"Could not read PDF: {type(exc).__name__}") from exc

    text = "\n\n".join(page.strip() for page in pages if page.strip())
    if not text.strip():
        # Almost always a scan. Local extraction cannot help; OCR or Document
        # Intelligence would be needed, so say so rather than index nothing.
        raise ParseError("No extractable text in this PDF - it is probably a scan, which needs OCR")

    title = None
    try:
        raw_title = (reader.metadata or {}).get("/Title")
        if raw_title and str(raw_title).strip():
            title = str(raw_title).strip()
    except Exception as exc:
        # A missing or malformed metadata dictionary is common and harmless;
        # the title is only a nicety, so note it and move on.
        logger.debug("No usable PDF title metadata: %s", exc)

    return ParsedDocument(text=text, page_count=len(pages), metadata_title=title)


# --- DOCX ------------------------------------------------------------------


def parse_docx(content: bytes) -> ParsedDocument:
    try:
        import docx
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ParseError("python-docx is not installed; run 'uv sync'") from exc

    try:
        document = docx.Document(io.BytesIO(content))
    except Exception as exc:
        raise ParseError(f"Could not read DOCX: {type(exc).__name__}") from exc

    blocks = [p.text.strip() for p in document.paragraphs if p.text.strip()]

    # Ingredient lists are very often laid out as a table, and dropping tables
    # would lose exactly the content the allergen filter depends on.
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))

    if not blocks:
        raise ParseError("DOCX contains no text")

    title = None
    try:
        core_title = document.core_properties.title
        if core_title and core_title.strip():
            title = core_title.strip()
    except Exception as exc:
        logger.debug("No usable DOCX title metadata: %s", exc)

    return ParsedDocument(text="\n".join(blocks), metadata_title=title)


# --- HTML ------------------------------------------------------------------

_SCRIPT_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]*\n\s*\n\s*")


def parse_html(content: bytes) -> ParsedDocument:
    """Tag stripping, deliberately not a full HTML parse.

    Recipe pages saved from a browser are the use case. Anything needing real
    DOM handling should be pasted in as text instead of growing a dependency.
    """
    import html as html_module

    raw = parse_text(content).text
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    stripped = _TAG.sub("\n", _SCRIPT_STYLE.sub(" ", raw))
    text = _WS.sub("\n\n", html_module.unescape(stripped)).strip()
    if not text:
        raise ParseError("HTML contains no text")

    title = html_module.unescape(title_match.group(1)).strip() if title_match else None
    return ParsedDocument(text=text, metadata_title=title or None)


# --- dispatch --------------------------------------------------------------

PARSERS: dict[str, Parser] = {
    ".txt": parse_text,
    ".md": parse_text,
    ".markdown": parse_text,
    ".rst": parse_text,
    ".pdf": parse_pdf,
    ".docx": parse_docx,
    ".html": parse_html,
    ".htm": parse_html,
}

SUPPORTED_EXTENSIONS = tuple(sorted(PARSERS))

# Magic bytes, checked so a .txt that is really a PDF (or vice versa) is
# routed by its content. The declared extension is a hint from the client.
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", ".pdf"),
    (b"PK\x03\x04", ".docx"),  # any OOXML/zip; only meaningful next to a .docx name
)


def sniff_extension(filename: str, content: bytes) -> str:
    """Pick the parser key for this file.

    Raises ``UnsupportedFileType`` if neither the name nor the content maps to
    a parser we have.
    """
    declared = ""
    if "." in filename:
        declared = "." + filename.rsplit(".", 1)[-1].lower()

    for magic, extension in _MAGIC:
        if content.startswith(magic):
            if extension == ".docx" and declared != ".docx":
                # A zip that is not claimed to be a DOCX is not a recipe.
                continue
            if declared and declared != extension:
                logger.info(
                    "File claims %s but its content is %s; using %s",
                    declared,
                    extension,
                    extension,
                )
            return extension

    if declared in PARSERS:
        if declared == ".pdf":
            # Claimed PDF without the header: the magic check above already
            # failed, so this file is not a PDF.
            raise ParseError("File is named .pdf but is not a PDF")
        return declared

    raise UnsupportedFileType(
        f"Unsupported file type {declared or '(none)'}. "
        f"Supported: {', '.join(SUPPORTED_EXTENSIONS)}"
    )


def parse(filename: str, content: bytes) -> ParsedDocument:
    """Parse by sniffed type. Raises UnsupportedFileType or ParseError."""
    if not content:
        raise ParseError("File is empty")
    extension = sniff_extension(filename, content)
    parsed = PARSERS[extension](content)
    logger.info(
        "Parsed %s as %s: %d chars, %d page(s)",
        filename,
        extension,
        len(parsed.text),
        parsed.page_count,
    )
    return parsed
