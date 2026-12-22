"""
Turn an uploaded file into plain text.

The first version did ``content.decode("utf-8", errors="ignore")`` on
everything, so a PDF became a few thousand characters of binary noise which
was then chunked and embedded. Each format gets a parser, chosen by extension
and verified against the file's magic bytes - a browser's declared content
type is not evidence.

Parsing happens locally (pypdf, python-docx) and this module stays
synchronous and network-free, because it is pure and the test suite depends on
that. For born-digital recipe files - short, mostly linear text - local
extraction is adequate and costs nothing per page.

A photo of a cookbook page and a scanned PDF have no text layer at all, so
local extraction cannot help. Those are recognised here and reported by
raising ``NeedsOcr``; the actual Azure AI Document Intelligence call is made by
``rags/ocr.py`` from the worker, never from this module and never from a
request. The split is the point: the decision "this file has no text" is cheap,
deterministic and testable, and the network call that follows is neither.
"""

from __future__ import annotations

import html as html_module
import io
import re
from dataclasses import dataclass
from typing import Literal, Protocol

import docx
from pypdf import PdfReader

from observability.logger import logger


class UnsupportedFileType(ValueError):
    """Raised for a file we have no parser for. Surfaces as a 415."""


class ParseError(ValueError):
    """Raised when a parser recognised the format but could not read it."""


class NeedsOcr(ParseError):
    """The file is readable, but its text is in pixels rather than characters.

    A ``ParseError`` subclass on purpose: a caller with no OCR available
    already treats it as a permanent, user-reportable failure, and one with
    OCR catches this specific type and makes the call. Carries whatever text
    the local parser *did* find, so a PDF with a thin text layer - a page
    number, a running header - can still be indexed on its own if OCR turns
    out to be unavailable, rather than being thrown away.
    """

    def __init__(self, message: str, *, partial_text: str = "", page_count: int = 1) -> None:
        super().__init__(message)
        self.partial_text = partial_text
        self.page_count = page_count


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
        # Almost always a scan. Local extraction cannot help, so hand the
        # decision up: a caller with OCR reads the pixels, one without reports
        # a file it cannot index.
        raise NeedsOcr(
            "No extractable text in this PDF - it is probably a scan, which needs OCR",
            page_count=len(pages),
        )

    title = None
    try:
        raw_title = reader.metadata.title if reader.metadata else None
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
    raw = parse_text(content).text
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    stripped = _TAG.sub("\n", _SCRIPT_STYLE.sub(" ", raw))
    text = _WS.sub("\n\n", html_module.unescape(stripped)).strip()
    if not text:
        raise ParseError("HTML contains no text")

    title = html_module.unescape(title_match.group(1)).strip() if title_match else None
    return ParsedDocument(text=text, metadata_title=title or None)


# --- images ----------------------------------------------------------------


def tiff_page_count(content: bytes) -> int:
    """Pages in a TIFF, by walking its chain of image file directories.

    A flatbed scanner's default output for two sides of a page is one
    multi-page TIFF, and claiming it is a single page would hand
    ``DocumentOcr.check_limits`` a number that defeats the whole point of the
    page cap: the service would return the first two pages, the document would
    index as though it were whole, and an allergen on page three would not
    exist. Walking the IFD chain needs no new dependency - a TIFF is a header,
    an offset, and a linked list of directories, each ending in the offset of
    the next or in zero.

    Returns 1 if the structure cannot be followed, which is the same answer a
    single-page file gives and leaves the post-call check below to catch it.
    """
    if len(content) < 8:
        return 1
    byteorder: Literal["little", "big"] = "little" if content.startswith(b"II") else "big"
    offset = int.from_bytes(content[4:8], byteorder)
    pages = 0
    seen: set[int] = set()
    # Bounded: a malformed or hostile file must not spin here, and nothing
    # this project accepts has thousands of pages.
    while 0 < offset < len(content) - 2 and offset not in seen and pages < 1000:
        seen.add(offset)
        entries = int.from_bytes(content[offset : offset + 2], byteorder)
        pages += 1
        next_offset_at = offset + 2 + entries * 12
        if next_offset_at + 4 > len(content):
            break
        offset = int.from_bytes(content[next_offset_at : next_offset_at + 4], byteorder)
    return max(pages, 1)


def parse_image(content: bytes) -> ParsedDocument:
    """A photo or a scan: all text, no characters.

    There is nothing to decode locally, so this exists to be *recognised* -
    ``sniff_extension`` routes images here, and this says what has to happen
    next. Pillow is deliberately not a dependency: nothing here needs to open
    the pixels, only to know that they are pixels, and how many of them there
    are.
    """
    # JPEG, PNG, BMP and WebP hold one image. TIFF is a container and
    # routinely holds several, so it is counted rather than assumed; HEIF can
    # too, but its box structure needs a real parser, which is why
    # ``DocumentOcr.read`` also checks the page count the service reports back.
    pages = tiff_page_count(content) if content[:4] in (b"II*\x00", b"MM\x00*") else 1
    raise NeedsOcr("This is an image, so its text has to be read by OCR", page_count=pages)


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
    ".jpg": parse_image,
    ".jpeg": parse_image,
    ".png": parse_image,
    ".tif": parse_image,
    ".tiff": parse_image,
    ".bmp": parse_image,
    ".webp": parse_image,
    ".heic": parse_image,
    ".heif": parse_image,
}

SUPPORTED_EXTENSIONS = tuple(sorted(PARSERS))

# Formats whose text lives in pixels. Every one of these goes to OCR
# unconditionally, so a caller can tell before parsing whether a file will
# need the network.
IMAGE_EXTENSIONS = frozenset(
    extension for extension, parser in PARSERS.items() if parser is parse_image
)

# Formats that carry a text layer which can be present, absent or thin. Only
# these get the per-page character check in ``parse`` below - a DOCX or an
# HTML file is never a scan.
TEXT_LAYER_EXTENSIONS = frozenset({".pdf"})

# Below this many characters per page, a text layer counts as absent and OCR
# takes over. The caller passes its own value from settings; this is the
# default so the pure functions stay usable without a Settings object.
MIN_CHARS_PER_PAGE = 50

# Magic bytes, checked so a .txt that is really a PDF (or vice versa) is
# routed by its content. The declared extension is a hint from the client.
#
# Images matter more here than anywhere else: a phone's share sheet is
# cheerfully inconsistent about filenames, and an HEIC arriving as
# "image.jpg" has to be sent to OCR as an HEIC, not rejected for lying.
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", ".pdf"),
    (b"PK\x03\x04", ".docx"),  # any OOXML/zip; only meaningful next to a .docx name
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)

# Container formats whose marker is not at offset 0. RIFF and ISO-BMFF both
# put a length or a size field first, so a prefix check cannot see them.
_MAGIC_AT_OFFSET: tuple[tuple[int, bytes, str], ...] = (
    (8, b"WEBP", ".webp"),  # RIFF....WEBP
    # ISO base media file format: a 4-byte box size, then "ftyp", then the
    # brand. HEIC from an iPhone is "heic"/"heix"; "mif1" is the still-image
    # brand a few cameras and converters emit.
    (4, b"ftypheic", ".heic"),
    (4, b"ftypheix", ".heic"),
    (4, b"ftyphevc", ".heic"),
    (4, b"ftypmif1", ".heic"),
    (4, b"ftypmsf1", ".heif"),
)


# The documented sizes of every BMP DIB header: BITMAPCOREHEADER through
# BITMAPV5HEADER. The value sits at offset 14 and is the one field a BMP
# cannot omit, because a decoder needs it to know which header it is reading.
_BMP_HEADER_SIZES = frozenset({12, 16, 40, 52, 56, 64, 108, 124})


def _is_bmp(content: bytes) -> bool:
    """BMP's signature is two bytes, which is not a signature.

    "BM" matches any text beginning with those letters - "BMW chili",
    "BMI-friendly lunches" - and a wrong answer is expensive in both
    directions. Too lax and a readable .txt is sent to OCR, spending a page of
    the monthly allowance before failing as "this is an image". Too strict and
    a real bitmap is refused outright, because ``sniff_extension`` turns a
    file named as an image that matches no image into a hard error.

    So the DIB header size at offset 14 is what identifies one. ``bfSize`` at
    offset 2 *should* hold the file's length and is checked first, but it is
    widely written as zero or as the pixel-data size alone by encoders that
    treat it as optional, and decoders ignore it - so a mismatch is not
    evidence against a file that then presents a valid header.
    """
    if not content.startswith(b"BM") or len(content) < 18:
        return False
    if int.from_bytes(content[2:6], "little") == len(content):
        return True
    return int.from_bytes(content[14:18], "little") in _BMP_HEADER_SIZES


def _magic_extension(content: bytes) -> str | None:
    """The extension this file's bytes claim, or None if nothing recognises them."""
    if _is_bmp(content):
        return ".bmp"
    for magic, extension in _MAGIC:
        if content.startswith(magic):
            return extension
    for offset, magic, extension in _MAGIC_AT_OFFSET:
        if content[offset : offset + len(magic)] == magic:
            # "RIFF....WEBP" - the first four bytes have to be RIFF too, or
            # this is some other file that happens to hold those four bytes.
            if extension == ".webp" and not content.startswith(b"RIFF"):
                continue
            return extension
    return None


def sniff_extension(filename: str, content: bytes) -> str:
    """Pick the parser key for this file.

    Raises ``UnsupportedFileType`` if neither the name nor the content maps to
    a parser we have.
    """
    declared = ""
    if "." in filename:
        declared = "." + filename.rsplit(".", 1)[-1].lower()

    sniffed = _magic_extension(content)
    # A zip that is not claimed to be a DOCX is not a recipe - it is a zip.
    if sniffed == ".docx" and declared != ".docx":
        sniffed = None

    if sniffed is not None:
        if declared and declared != sniffed and PARSERS.get(declared) is not PARSERS[sniffed]:
            # Only worth a line when the two disagree about the *parser*.
            # ".jpg" named ".jpeg" is not news; ".pdf" that is really a PNG is.
            logger.info(
                "File claims %s but its content is %s; using %s",
                declared,
                sniffed,
                sniffed,
            )
        return sniffed

    if declared in PARSERS:
        if declared == ".pdf":
            # Claimed PDF without the header: the magic check above already
            # failed, so this file is not a PDF.
            raise ParseError("File is named .pdf but is not a PDF")
        if declared in IMAGE_EXTENSIONS:
            # Named as an image and matching no image signature. Sending it to
            # OCR would spend a page on a file that is not a picture.
            raise ParseError(f"File is named {declared} but is not an image")
        return declared

    raise UnsupportedFileType(
        f"Unsupported file type {declared or '(none)'}. "
        f"Supported: {', '.join(SUPPORTED_EXTENSIONS)}"
    )


def parse(
    filename: str, content: bytes, *, min_chars_per_page: int = MIN_CHARS_PER_PAGE
) -> ParsedDocument:
    """Parse by sniffed type.

    Raises ``UnsupportedFileType``, ``ParseError``, or ``NeedsOcr`` when the
    file's text is in pixels - an image always, a PDF whose text layer yields
    fewer than ``min_chars_per_page`` characters a page. That threshold is what
    keeps the OCR bill at zero for born-digital uploads, which are most of
    them: the local parse runs first and the network call is the fallback,
    never the default.
    """
    if not content:
        raise ParseError("File is empty")
    extension = sniff_extension(filename, content)
    parsed = PARSERS[extension](content)

    if extension in TEXT_LAYER_EXTENSIONS:
        pages = max(parsed.page_count, 1)
        if len(parsed.text.strip()) < min_chars_per_page * pages:
            raise NeedsOcr(
                f"This PDF yielded only {len(parsed.text.strip())} characters across "
                f"{pages} page(s), so its text is almost certainly an image",
                partial_text=parsed.text,
                page_count=pages,
            )

    logger.info(
        "Parsed %s as %s: %d chars, %d page(s)",
        filename,
        extension,
        len(parsed.text),
        parsed.page_count,
    )
    return parsed
