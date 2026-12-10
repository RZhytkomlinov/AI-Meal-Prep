"""Document parsing and file-type sniffing."""

from __future__ import annotations

import pytest

from rags.indexer import safe_blob_name
from rags.parsers import (
    ParseError,
    UnsupportedFileType,
    parse,
    parse_html,
    parse_text,
    sniff_extension,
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
        sniff_extension("photo.jpeg", b"\xff\xd8\xff\xe0")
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
