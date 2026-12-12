"""Article citation parsing and filename generation."""

import re

_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*]')
_YEAR = re.compile(r"\((\d{4})\)")
_TITLE_PATTERNS = (
    r"\)\.\s*([^\.]+)\.",
    r"\)\s*([^\.]+)\.",
    r">\s*([^<>\.]+)\.",
)


def _first_segment(text: str, delimiters: tuple[str, ...]) -> str | None:
    for delimiter in delimiters:
        if delimiter in text:
            return text.split(delimiter, 1)[0].strip()
    return None


def extract_metadata(html_content: str) -> dict[str, str] | None:
    """Read the year and title from a ``#citation`` block."""
    if not html_content:
        return None
    try:
        from selectolax.lexbor import LexborHTMLParser

        citation = LexborHTMLParser(html_content).css_first("div#citation")
        if citation is None:
            return None
        text = citation.text()
        year_match = _YEAR.search(text)
        if not year_match:
            return None
        year = year_match.group(1)

        italic = citation.css_first("i")
        title = None
        title_text = italic.text() if italic else ""
        if len(title_text) > 10:
            title = title_text.partition(". " if ". " in title_text else ",")[0]

        if not title or len(title) < 10:
            after_year = text[year_match.end() :].strip()
            if after_year:
                if after_year.startswith(")."):
                    after_year = after_year[2:].strip()
                    title = _first_segment(after_year, (". ", ", ")) or after_year
                else:
                    title = _first_segment(after_year, (". ", ", ", ". doi:", ". DOI:")) or title

            if not title or len(title) < 10:
                for pattern in _TITLE_PATTERNS:
                    match = re.search(pattern, citation.html)
                    if match and len(match.group(1).strip()) > 10:
                        title = match.group(1).strip()
                        break

        if not title:
            return None
        return {"title": re.sub(r"<[^>]+>", "", title).strip(), "year": year}
    except Exception as exc:
        print(f"Error extracting metadata: {exc}")
        return None


def generate_filename_from_metadata(title: str, year: str, original_identifier: str) -> str:
    """Build a sanitized ``[year] - title.pdf`` name with an identifier fallback."""
    safe_title = _UNSAFE_FILENAME.sub("_", title)
    if len(safe_title) > 80:
        safe_title = safe_title[:80].rstrip() + "..."
    if len(safe_title) < 5:
        safe_title = _UNSAFE_FILENAME.sub("_", original_identifier)
    return f"[{year}] - {safe_title}"[:100] + ".pdf"
