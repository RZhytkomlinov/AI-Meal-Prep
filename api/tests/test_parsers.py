"""Document parsing and file-type sniffing."""

from __future__ import annotations

import socket

import pytest

from rags.indexer import safe_blob_name
from rags.parsers import (
    IMAGE_EXTENSIONS,
    PARSERS,
    NeedsOcr,
    ParsedDocument,
    ParseError,
    UnsupportedFileType,
    parse,
    parse_html,
    parse_text,
    sniff_extension,
    tiff_page_count,
)


def test_plain_text_round_trips():
    assert parse_text(b"hello\nworld").text == "hello\nworld"


def test_text_falls_back_through_encodings():
    """cp1252 bytes that are invalid UTF-8 must still produce usable text
    rather than being silently mangled."""
    assert "caf" in parse_text("café".encode("cp1252")).text


def test_utf8_bom_is_stripped():
    assert parse_text("# Recipe".encode("utf-8-sig")).text.startswith("# Recipe")


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        ("recipe.md", b"# Title", ".md"),
        ("recipe.txt", b"title", ".txt"),
        ("notes.markdown", b"x", ".markdown"),
        ("page.html", b"<html></html>", ".html"),
        ("doc.pdf", b"%PDF-1.7 ...", ".pdf"),
    ],
)
def test_sniff_extension_accepts_supported_types(filename, content, expected):
    assert sniff_extension(filename, content) == expected


def test_sniff_prefers_content_over_a_wrong_extension():
    """A declared extension is a hint from the client; magic bytes are
    evidence."""
    assert sniff_extension("actually-a-pdf.txt", b"%PDF-1.4 junk") == ".pdf"


def test_sniff_rejects_a_fake_pdf():
    """Named .pdf without the header: parsing it as text would embed binary
    noise, which is what the first version did to every PDF."""
    with pytest.raises(ParseError, match="not a PDF"):
        sniff_extension("claims.pdf", b"this is not a pdf at all")


def test_sniff_rejects_unsupported_types():
    with pytest.raises(UnsupportedFileType):
        sniff_extension("sheet.xlsx", b"\x00\x01binary")
    with pytest.raises(UnsupportedFileType):
        sniff_extension("noextension", b"some text")


def test_sniff_ignores_a_zip_not_claiming_to_be_docx():
    with pytest.raises(UnsupportedFileType):
        sniff_extension("archive.zip", b"PK\x03\x04rest")


def test_parse_rejects_an_empty_file():
    with pytest.raises(ParseError, match="empty"):
        parse("recipe.md", b"")


def test_html_strips_tags_scripts_and_styles():
    html = (
        b"<html><head><title>Carbonara</title><style>p{color:red}</style>"
        b"<script>alert(1)</script></head><body><h1>Carbonara</h1>"
        b"<p>400g spaghetti &amp; 4 eggs</p></body></html>"
    )
    parsed = parse_html(html)
    assert parsed.metadata_title == "Carbonara"
    assert "400g spaghetti & 4 eggs" in parsed.text
    assert "alert" not in parsed.text
    assert "color:red" not in parsed.text
    assert "<" not in parsed.text


def test_html_with_no_text_raises():
    with pytest.raises(ParseError):
        parse_html(b"<html><body></body></html>")


# --- blob naming -----------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "../../etc/passwd",
        "..\\..\\windows\\system32",
        "/absolute/path/recipe.md",
        "subdir/recipe.md",
        "./recipe.md",
    ],
)
def test_safe_blob_name_strips_path_components(raw):
    """An upload must not be able to escape the user's blob prefix."""
    result = safe_blob_name(raw)
    assert "/" not in result
    assert "\\" not in result
    assert not result.startswith(".")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pasta.md", "pasta.md"),
        ("my recipe.txt", "my recipe.txt"),
        # A space is a legal blob-name character and is kept, as in the case
        # above; only the apostrophe is replaced.
        ("grandma's stew.md", "grandma_s stew.md"),
        ("café.md", "caf_.md"),
        ("///", "upload"),
        ("", "upload"),
    ],
)
def test_safe_blob_name_values(raw, expected):
    assert safe_blob_name(raw) == expected


# --- images: recognised here, read by OCR elsewhere ------------------------

# Real signatures, not plausible ones. A phone's share sheet renames files
# cheerfully, so the bytes are the only evidence of what a file is.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
TIFF_LE = b"II*\x00" + b"\x00" * 32
TIFF_BE = b"MM\x00*" + b"\x00" * 32
# A real BMP carries its own file size as a little-endian uint32 at offset 2,
# and that - not the two letters "BM" - is what identifies one.
BMP = b"BM" + (36).to_bytes(4, "little") + b"\x00" * 30
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 16


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        ("page.jpg", JPEG, ".jpg"),
        ("page.jpeg", JPEG, ".jpg"),
        ("scan.png", PNG, ".png"),
        ("scan.tif", TIFF_LE, ".tif"),
        ("scan.tiff", TIFF_BE, ".tif"),
        ("scan.bmp", BMP, ".bmp"),
        ("page.webp", WEBP, ".webp"),
        ("IMG_4013.heic", HEIC, ".heic"),
    ],
)
def test_sniff_recognises_images_by_their_bytes(filename, content, expected):
    assert sniff_extension(filename, content) == expected


def test_an_heic_shared_as_a_jpg_is_still_read_as_an_heic():
    """iOS shares an HEIC under a .jpg name often enough that rejecting it for
    lying would break the commonest upload on the commonest device. The bytes
    decide, and both routes end at OCR anyway."""
    assert sniff_extension("IMG_4013.jpg", HEIC) == ".heic"


@pytest.mark.parametrize(
    "text",
    [
        b"BMW chili recipe\n- 2 eggs\n- 400g beef",
        b"BMI-friendly lunches for the week",
        b"BM",
    ],
)
def test_text_beginning_bm_is_not_a_bitmap(text):
    """ "BM" is two bytes, which is not a signature. Prose beginning with those
    letters was classified as an image and sent to OCR: a page of the monthly
    allowance spent on a readable .txt, which then failed as "this is an
    image". A real BMP's own size field at offset 2 is the check that
    distinguishes the two."""
    assert sniff_extension("notes.txt", text) == ".txt"
    assert parse("notes.txt", text).text == text.decode()


def test_a_bitmap_whose_size_field_disagrees_is_not_trusted():
    """Truncated, padded, or simply not a BMP. Either way it is not worth a
    page."""
    with pytest.raises(UnsupportedFileType):
        sniff_extension("thing.bin", b"BM" + (999).to_bytes(4, "little") + b"\x00" * 30)


def test_webp_needs_riff_at_the_front_too():
    """ "WEBP" at offset 8 is four bytes that any file may happen to hold; it
    only means WebP inside a RIFF container."""
    with pytest.raises(UnsupportedFileType):
        sniff_extension("thing.bin", b"XXXXXXXXWEBPmore")


def _tiff(pages: int) -> bytes:
    """A minimal little-endian TIFF with ``pages`` image file directories.

    Each directory here holds zero entries, so it is two zero bytes followed by
    the four-byte offset of the next - which is all ``tiff_page_count`` reads.
    """
    header_length = 8
    directory_length = 6
    body = b""
    for index in range(pages):
        start = header_length + index * directory_length
        following = start + directory_length if index + 1 < pages else 0
        body += (0).to_bytes(2, "little") + following.to_bytes(4, "little")
    return b"II*\x00" + header_length.to_bytes(4, "little") + body


@pytest.mark.parametrize("pages", [1, 2, 3, 12])
def test_a_multi_page_tiff_reports_its_real_page_count(pages):
    """A flatbed scanner's default output for a two-sided page is one
    multi-page TIFF. Reporting it as a single page would hand the OCR limit
    check a number that defeats it: the free tier returns the first two pages,
    the document indexes as though it were whole, and an allergen on page three
    does not exist."""
    with pytest.raises(NeedsOcr) as caught:
        parse("scan.tif", _tiff(pages))
    assert caught.value.page_count == pages


def test_an_unwalkable_tiff_falls_back_to_one_page():
    """Not a crash and not a guess upwards: one page is what a single-page file
    reports, and `DocumentOcr.read` checks the count the service returns
    against its own cap afterwards."""
    assert tiff_page_count(b"II*\x00" + (9999).to_bytes(4, "little")) == 1
    assert tiff_page_count(b"II") == 1


def test_a_tiff_whose_directories_loop_does_not_hang():
    """A directory pointing at itself is a two-line denial of service
    otherwise."""
    looping = (
        b"II*\x00"
        + (8).to_bytes(4, "little")
        + (0).to_bytes(2, "little")
        + (8).to_bytes(4, "little")
    )
    assert tiff_page_count(looping) == 1


def test_sniff_rejects_a_file_named_as_an_image_that_is_not_one():
    """Sending it to OCR would spend a page of the monthly allowance on
    something that is not a picture."""
    with pytest.raises(ParseError, match="not an image"):
        sniff_extension("recipe.png", b"this is plainly text, not a PNG")


@pytest.mark.parametrize("extension", sorted(IMAGE_EXTENSIONS))
def test_every_image_extension_routes_to_ocr(extension):
    content = {
        ".jpg": JPEG,
        ".jpeg": JPEG,
        ".png": PNG,
        ".tif": TIFF_LE,
        ".tiff": TIFF_LE,
        ".bmp": BMP,
        ".webp": WEBP,
        ".heic": HEIC,
        ".heif": HEIC,
    }[extension]
    with pytest.raises(NeedsOcr):
        parse(f"page{extension}", content)


def test_needs_ocr_is_a_parse_error():
    """A caller with no OCR already treats a ParseError as permanent and
    user-reportable, which is exactly right for a photo it cannot read. One
    with OCR catches the narrower type."""
    assert issubclass(NeedsOcr, ParseError)


def test_parsers_make_no_network_call(monkeypatch):
    """This module is pure on purpose: the decision "this file has no text" is
    cheap and testable, and the call that follows is neither. Nothing here may
    reach for a socket."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("rags.parsers must not open a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    with pytest.raises(NeedsOcr):
        parse("page.jpg", JPEG)
    assert parse("recipe.md", b"# Carbonara\n- 4 eggs").text


# --- the thin text layer ---------------------------------------------------
#
# The rule that keeps the OCR bill at zero: a PDF is parsed locally first, and
# only a text layer thin enough to be a scan artefact (a page number, a running
# header) sends it to OCR. Exercised through the registry rather than with a
# handcrafted scanned PDF, because the threshold is what is under test, not
# pypdf.


def _pdf_yielding(text: str, pages: int):
    def parser(_content: bytes) -> ParsedDocument:
        return ParsedDocument(text=text, page_count=pages)

    return parser


@pytest.mark.parametrize(
    ("text", "pages", "needs_ocr"),
    [
        ("", 1, True),
        ("3", 1, True),
        ("Chapter 7   103", 2, True),  # a header and a page number over two pages
        ("x" * 49, 1, True),
        ("x" * 50, 1, False),
        ("x" * 99, 2, True),  # 50 a page is the bar, so two pages need 100
        ("x" * 100, 2, False),
    ],
)
def test_a_thin_pdf_text_layer_goes_to_ocr(monkeypatch, text, pages, needs_ocr):
    monkeypatch.setitem(PARSERS, ".pdf", _pdf_yielding(text, pages))
    if needs_ocr:
        with pytest.raises(NeedsOcr):
            parse("scan.pdf", b"%PDF-1.7 ...")
    else:
        assert parse("scan.pdf", b"%PDF-1.7 ...").text == text


def test_the_threshold_is_the_callers_to_set(monkeypatch):
    """The worker passes DOCUMENT_INTELLIGENCE_MIN_CHARS_PER_PAGE, so a
    deployment can decide how eager it is to spend a page."""
    monkeypatch.setitem(PARSERS, ".pdf", _pdf_yielding("x" * 60, 1))
    assert parse("scan.pdf", b"%PDF-", min_chars_per_page=50).text
    with pytest.raises(NeedsOcr):
        parse("scan.pdf", b"%PDF-", min_chars_per_page=100)


def test_a_thin_pdf_carries_its_partial_text_up(monkeypatch):
    """So a deployment without OCR indexes the little it has instead of
    throwing it away."""
    monkeypatch.setitem(PARSERS, ".pdf", _pdf_yielding("Grandma's cake, page 3", 1))
    with pytest.raises(NeedsOcr) as caught:
        parse("scan.pdf", b"%PDF-")
    assert caught.value.partial_text == "Grandma's cake, page 3"
    assert caught.value.page_count == 1


def test_a_full_pdf_never_reaches_ocr(monkeypatch):
    """The lever that matters most: most "PDF of a recipe" is born-digital,
    and a born-digital file must cost nothing."""
    monkeypatch.setitem(PARSERS, ".pdf", _pdf_yielding(RECIPE_TEXT, 1))
    assert "guanciale" in parse("carbonara.pdf", b"%PDF-1.7").text


RECIPE_TEXT = """Spaghetti Carbonara
Ingredients
400g spaghetti, 150g guanciale, 4 egg yolks, 60g pecorino.
Method
Boil the pasta, render the guanciale, combine off the heat.
"""


def test_non_pdf_formats_are_never_checked_for_a_thin_layer():
    """A DOCX, an HTML file or a .txt is never a scan, so a short one is
    short rather than unreadable - and must not be billed for OCR."""
    assert parse("note.txt", b"4 eggs").text == "4 eggs"
    assert parse("note.md", b"# Eggs").text == "# Eggs"


def _bmp(*, declared_size: int, header_size: int = 40) -> bytes:
    return (
        b"BM"
        + declared_size.to_bytes(4, "little")
        + b"\x00" * 8
        + header_size.to_bytes(4, "little")
        + b"\x00" * 20
    )


@pytest.mark.parametrize("header_size", [12, 40, 108, 124])
def test_a_bitmap_whose_writer_left_bfsize_alone_is_still_a_bitmap(header_size):
    """`bfSize` should hold the file's length and is widely written as zero, or
    as the pixel-data size alone, by encoders that treat it as optional -
    decoders ignore it. Refusing those would be worse than the problem being
    solved, because a file named as an image that matches no image is a hard
    error, so the user would be told their real .bmp "is not an image"."""
    assert sniff_extension("scan.bmp", _bmp(declared_size=0, header_size=header_size)) == ".bmp"


def test_a_bitmap_is_identified_by_its_dib_header_size():
    """Which is the one field a BMP cannot omit: a decoder needs it to know
    which of the seven header layouts it is reading."""
    assert sniff_extension("x.bmp", _bmp(declared_size=0, header_size=40)) == ".bmp"
    with pytest.raises(UnsupportedFileType):
        sniff_extension("x.bin", _bmp(declared_size=0, header_size=37))
