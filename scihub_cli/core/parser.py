"""
HTML content parsing and URL extraction.
"""

import re
from urllib.parse import urljoin, urlparse

from ..utils.logging import get_logger
from .challenge_detection import is_challenge_url, is_self_reference_url
from .pdf_link_extractor import _rank_pdf_candidates

logger = get_logger(__name__)


class ContentParser:
    """Handles HTML parsing and URL extraction."""

    _FALLBACK_MIN_SCORE = 850
    _SCIHUB_BLOCK_TOKENS = (
        "scientific mutual aid community",
        "you can request this article",
        "no matching proxies found",
        "please try searching the corresponding doi again",
        "you can close this page and check later if the article has been downloaded",
        "just a moment...",
        "enable javascript and cookies to continue",
        "window._cf_chl_opt",
        "/cdn-cgi/challenge-platform/",
        "__cf_chl",
        "cf-error-details",
        "cloudflare ray id",
        "verification - sci-hub",
        "cf-turnstile",
        "/api/verify-turnstile",
    )

    def extract_download_url(
        self, html_content: str, base_mirror: str, article_url: str | None = None
    ) -> str | None:
        """Extract the PDF download URL from Sci-Hub HTML."""
        if self._looks_like_scihub_block_page(html_content):
            logger.warning("Detected Sci-Hub block page; no PDF available")
            return None
        from selectolax.lexbor import LexborHTMLParser

        soup = LexborHTMLParser(html_content)

        # Preserve the historical preference order and skip invalid candidates in place.
        for candidate, label in self._iter_html_candidates(soup, html_content):
            result = self._clean_candidate(candidate, base_mirror, article_url)
            if result:
                logger.debug("Found %s: %s", label, result)
                return result

        # Fallback to generic high-confidence PDF extraction for JS-heavy pages.
        # Keep a high threshold so challenge/tracker tokens are ignored.
        for score, candidate in _rank_pdf_candidates(html_content, base_mirror, soup):
            lowered = candidate.lower()
            if score < self._FALLBACK_MIN_SCORE:
                continue
            if ".pdf" not in lowered and "/downloads/" not in lowered and "/pdf/" not in lowered:
                continue
            result = self._clean_candidate(candidate, base_mirror, article_url)
            if result:
                logger.debug(f"Found download link via ranked fallback (score={score}): {result}")
                return result

        logger.warning("Could not find download URL in HTML")
        return None

    @staticmethod
    def _iter_html_candidates(soup, html_content: str):
        button_pattern = r"location\.href=['\"]([^'\"]+)['\"]"
        for button in soup.css("button[onclick]"):
            match = re.search(button_pattern, button.attributes.get("onclick") or "")
            if match and match.group(1):
                yield match.group(1), "download button (onclick)"

        for iframe in soup.css("iframe#pdf[src]"):
            yield iframe.attributes.get("src"), "download iframe"
        for iframe in soup.css("iframe[src]"):
            src = iframe.attributes.get("src") or ""
            if re.search(r"(?:/downloads/|\.pdf)(?:\?|#|$)", src, re.I):
                yield src, "generic download iframe"

        for anchor in soup.css("a[href]"):
            href = anchor.attributes.get("href")
            if href and re.search(r"download", anchor.text(deep=True, separator=" "), re.I):
                yield href, "download button"
        for anchor in soup.css("a[href]"):
            href = anchor.attributes.get("href") or ""
            if re.search(r"(?:/downloads/|\.pdf)(?:\?|#|$)", href, re.I):
                yield href, "direct PDF link"

        for embed in soup.css('embed[type="application/pdf"][src]'):
            yield embed.attributes.get("src"), "embedded PDF"

        patterns = (
            r"location\.href=['\"]([^'\"]+)['\"]",
            r'href=["\'](/downloads/[^"\']+)["\']',
            r'src=["\'](/downloads/[^"\']+\.pdf)["\']',
            r"/downloads/[^\"'<>\s]+\.pdf",
        )
        for pattern in patterns:
            for match in re.finditer(pattern, html_content):
                candidate = match.group(match.lastindex or 0).split("#", 1)[0]
                if candidate:
                    yield candidate, "HTML pattern"

    def _clean_candidate(self, url: str, base_mirror: str, article_url: str | None) -> str | None:
        if not url or not url.strip():
            return None
        fixed = self._fix_url_format(url, article_url or base_mirror)
        return self._clean_url(fixed) if self._candidate_allowed(fixed, article_url) else None

    @staticmethod
    def _candidate_allowed(url: str, article_url: str | None) -> bool:
        if is_challenge_url(url):
            return False
        return not article_url or not is_self_reference_url(url, article_url)

    @classmethod
    def _looks_like_scihub_block_page(cls, html_content: str) -> bool:
        if not html_content:
            return False
        lowered = html_content.lower()
        return any(token in lowered for token in cls._SCIHUB_BLOCK_TOKENS)

    def _fix_url_format(self, url: str, mirror: str) -> str:
        """Fix common URL formatting issues."""
        url = self._unescape_url(url).strip()
        # Handle relative URLs (starting with /)
        if url.startswith("/"):
            parsed_mirror = urlparse(mirror)
            base_url = f"{parsed_mirror.scheme}://{parsed_mirror.netloc}"
            return urljoin(base_url, url)

        # Handle relative URLs without leading slash
        if not url.startswith("http") and "://" not in url:
            return urljoin(mirror, url)

        # Handle incorrectly formatted domain (sci-hub.sedownloads)
        parsed = urlparse(url)
        if "downloads" in parsed.netloc:
            domain = parsed.netloc.split("downloads")[0]
            path = f"/downloads{parsed.netloc.split('downloads')[1]}{parsed.path}"
            query = f"?{parsed.query}" if parsed.query else ""
            return f"https://{domain}{path}{query}"

        return url

    def _clean_url(self, url: str) -> str:
        """Clean the URL by removing fragments and adding download parameter."""
        url = self._unescape_url(url).strip()
        # Remove the fragment (anything after #)
        if "#" in url:
            url = url.split("#")[0]

        # Add the download parameter if not already present
        if "download=true" not in url:
            url += ("&" if "?" in url else "?") + "download=true"

        return url

    def _unescape_url(self, url: str) -> str:
        """Normalize backslash-escaped URLs from Sci-Hub HTML."""
        if "\\" not in url:
            return url
        url = url.replace("\\/", "/")
        return url.replace("\\", "")
