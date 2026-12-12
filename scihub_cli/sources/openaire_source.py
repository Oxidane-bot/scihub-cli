"""
Resolve DOIs to open repository links through the OpenAIRE Graph API.
"""

from __future__ import annotations

import re
from typing import Any

from ..utils.logging import get_logger
from ..utils.retry import PermanentError
from .api_source_base import MetadataAPISource
from .source_helpers import http_url_host, looks_like_repository_pdf_url, normalize_doi

logger = get_logger(__name__)


class OpenAireSource(MetadataAPISource):
    """OpenAIRE open-access source."""

    _PDFFT_MARKER = "/pdfft"

    def __init__(self, timeout: int = 30, *, fast_fail: bool = False):
        self._configure_api_client(timeout, fast_fail, "scihub-cli/1.0 (OpenAIRE OA lookup)")
        self.base_url = "https://api.openaire.eu/graph/v2/researchProducts"

    @property
    def name(self) -> str:
        return "OpenAIRE"

    def _fetch_from_api(self, doi: str) -> dict[str, Any] | None:
        try:
            data = (
                self._request_json(self.base_url, doi, {"pid": doi}, cooldown_on_fast_fail=True)
                or {}
            )
            results = self._search_results(data, doi)
            exact = [
                result
                for result in results
                if isinstance(result, dict)
                and self._metadata_matches_doi(result.get("metadata"), doi)
            ]
            ordered = exact + [result for result in results if result not in exact]

            for result in ordered:
                metadata = result.get("metadata") if isinstance(result, dict) else None
                if not isinstance(metadata, dict):
                    continue
                ranked = self._extract_ranked_url_records(metadata, doi=doi)
                if not ranked:
                    continue
                is_oa = any(is_open for _url, _rank, is_open in ranked)

                for rank in sorted({rank for _url, rank, _open in ranked}, reverse=True):
                    urls = [
                        url
                        for url, item_rank, _open in ranked
                        if item_rank == rank and not self._should_skip_pdf_url(url)
                    ]
                    pdf_url = next((url for url in urls if self._looks_like_pdf_url(url)), None)
                    if not pdf_url:
                        pdf_url = self._landing_fallback(urls)
                    if pdf_url:
                        title, year = self._extract_selected_metadata(
                            metadata, doi=doi, match_rank=rank
                        )
                        return {
                            "title": title,
                            "year": year,
                            "journal": "",
                            "is_oa": is_oa,
                            "pdf_url": pdf_url,
                            "source": "OpenAIRE",
                        }
            raise PermanentError("No OA URL found")
        except (KeyError, ValueError, TypeError) as error:
            logger.warning("[OpenAIRE] Error parsing response for %s: %s", doi, error)
            raise PermanentError(f"Parse error: {error}") from error

    @classmethod
    def _search_results(cls, data: dict, doi: str) -> list[dict]:
        """Adapt Graph v2 instances for the existing URL and metadata ranking."""
        if not isinstance(data, dict):
            return []
        if "results" not in data:
            # Older Search API responses already use the nested OAF format.
            return cls._ensure_list(
                ((data.get("response") or {}).get("results") or {}).get("result")
            )

        def _dois(node: dict) -> set[str]:
            return {
                cls._normalize_doi_for_match(pid.get("value"))
                for pid in cls._ensure_list(node.get("pids"))
                if isinstance(pid, dict) and str(pid.get("scheme")).lower() == "doi"
            }

        target = cls._normalize_doi_for_match(doi)
        results = []
        for work in cls._ensure_list(data["results"]):
            if not isinstance(work, dict):
                continue
            work_dois = _dois(work)
            instances = []
            for item in cls._ensure_list(work.get("instances")):
                if not isinstance(item, dict):
                    continue
                access = item.get("accessRight")
                if not isinstance(access, dict) or access.get("label") != "OPEN":
                    continue
                # Graph can merge preprints, translations and published papers.
                # Inherit a work DOI only when the work identifies one paper.
                item_dois = _dois(item)
                if (item_dois or work_dois) != {target}:
                    continue
                instances.append(
                    {
                        "pid": target if item_dois else None,
                        "url": item.get("urls"),
                        "accessright": "OPEN",
                        "publicationDate": item.get("publicationDate"),
                    }
                )
            if instances:
                record = {
                    "pid": target,
                    "title": work.get("mainTitle"),
                    "publicationDate": work.get("publicationDate"),
                    "children": {"instance": instances},
                }
                results.append({"metadata": {"oaf:entity": {"oaf:result": record}}})
        return results

    @staticmethod
    def _ensure_list(value: Any) -> list[Any]:
        return value if isinstance(value, list) else ([] if value is None else [value])

    @staticmethod
    def _extract_text_values(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return [str(value)]
        if isinstance(value, list):
            return [text for item in value for text in OpenAireSource._extract_text_values(item)]
        if isinstance(value, dict):
            text = value.get("$")
            if text is None:
                text = value.get("@value")
            return [str(text)] if text is not None else []
        return []

    def _extract_instance_urls(self, instance: dict[str, Any]) -> list[str]:
        urls: list[str] = []
        for item in self._ensure_list(instance.get("url")):
            urls.extend(self._extract_text_values(item))
        for webresource in self._ensure_list(instance.get("webresource")):
            if isinstance(webresource, dict):
                urls.extend(self._extract_text_values(webresource.get("url")))
            else:
                urls.extend(self._extract_text_values(webresource))
        return [url.strip() for url in urls if isinstance(url, str) and self._is_http_url(url)]

    @staticmethod
    def _is_http_url(url: str) -> bool:
        return bool(http_url_host(url))

    def _extract_accessright(self, instance: dict[str, Any]) -> str:
        access = instance.get("accessright")
        if isinstance(access, dict):
            classid = (
                access.get("@classid")
                or access.get("@classname")
                or access.get("$")
                or access.get("@value")
            )
            return str(classid or "").upper()
        if isinstance(access, str):
            return access.upper()
        return ""

    @classmethod
    def _normalize_doi_for_match(cls, value: Any) -> str:
        return normalize_doi(value).rstrip(".,; ")

    @classmethod
    def _node_pid_values(cls, node: Any) -> list[str]:
        if not isinstance(node, dict):
            return []
        values: list[str] = []
        for key in ("pid", "originalId", "alternateidentifier", "alternateIdentifier"):
            for item in cls._ensure_list(node.get(key)):
                values.extend(cls._extract_text_values(item))
        return values

    @classmethod
    def _node_matches_doi(cls, node: Any, doi: str) -> bool:
        requested = cls._normalize_doi_for_match(doi)
        if not requested:
            return False
        return any(
            cls._normalize_doi_for_match(value) == requested for value in cls._node_pid_values(node)
        )

    @classmethod
    def _metadata_nodes(cls, value: Any):
        """Walk only bibliographic containers, never arbitrary URL payloads."""
        stack = [value]
        keys = ("metadata", "oaf:entity", "oaf:result", "children", "result", "instance")
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(reversed(node))
            elif isinstance(node, dict):
                yield node
                stack.extend(node[key] for key in reversed(keys) if key in node)

    @classmethod
    def _metadata_matches_doi(cls, metadata: Any, doi: str) -> bool:
        return any(cls._node_matches_doi(node, doi) for node in cls._metadata_nodes(metadata))

    def _iter_instance_records(
        self, metadata: dict[str, Any], *, doi: str | None = None
    ) -> list[tuple[dict[str, Any], int]]:
        entity = metadata.get("oaf:entity") or {}
        result = entity.get("oaf:result") or {}
        target = doi or ""
        parent_rank = 1 if self._node_matches_doi(result, target) else 0
        children = result.get("children") or {}
        roots = []
        for child in self._ensure_list(children.get("result")):
            if isinstance(child, dict):
                rank = 2 if self._node_matches_doi(child, target) else parent_rank
                roots.append((child.get("instance"), rank))
        roots.extend((node, parent_rank) for node in self._ensure_list(children.get("instance")))
        roots.append((result.get("instance"), parent_rank))

        records: list[tuple[dict[str, Any], int]] = []
        stack = list(reversed(roots))
        while stack:
            value, inherited_rank = stack.pop()
            if isinstance(value, list):
                stack.extend((item, inherited_rank) for item in reversed(value))
            elif isinstance(value, dict):
                rank = 2 if self._node_matches_doi(value, target) else inherited_rank
                nested = value.get("instance")
                if nested is None:
                    records.append((value, rank))
                else:
                    if self._extract_instance_urls(value):
                        records.append((value, rank))
                    stack.append((nested, rank))
        return records

    def _extract_ranked_url_records(
        self, metadata: dict[str, Any], *, doi: str | None = None
    ) -> list[tuple[str, int, bool]]:
        """Extract ``(url, PID rank, OA)`` records in download order."""

        records = self._iter_instance_records(metadata, doi=doi)
        ranked: list[tuple[int, int, int, int, str, bool]] = []
        for order, (instance, match_rank) in enumerate(records):
            access = self._extract_accessright(instance)
            is_open = access in {"OPEN", "OA", "OPEN ACCESS"}
            for url in self._extract_instance_urls(instance):
                if not url:
                    continue
                score = match_rank * 10_000
                if is_open:
                    score += 1_000
                if self._looks_like_pdf_url(url):
                    score += 500
                ranked.append((score, match_rank, -order, 0 if is_open else 1, url, is_open))

        # De-duplicate after ranking so duplicate url/webresource fields do
        # not consume candidate slots or alter ordering.
        ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
        deduped: list[tuple[str, int, bool]] = []
        seen: set[str] = set()
        for _score, match_rank, _order, _access, url, is_open in ranked:
            if url in seen:
                continue
            seen.add(url)
            deduped.append((url, match_rank, is_open))
        return deduped

    def _extract_ranked_urls(
        self, metadata: dict[str, Any], *, doi: str | None = None
    ) -> list[tuple[str, bool]]:
        """Extract repository URLs ordered by exact PID, OA, and PDF signal."""

        return [
            (url, is_open)
            for url, _match_rank, is_open in self._extract_ranked_url_records(metadata, doi=doi)
        ]

    @classmethod
    def _iter_pid_matching_nodes(cls, value: Any, doi: str) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        stack = [(value, False)]
        keys = ("metadata", "oaf:entity", "oaf:result", "children", "result", "instance")
        while stack:
            current, in_exact_branch = stack.pop()
            if isinstance(current, list):
                stack.extend((item, in_exact_branch) for item in reversed(current))
            elif isinstance(current, dict):
                in_exact_branch |= cls._node_matches_doi(current, doi)
                if in_exact_branch:
                    nodes.append(current)
                stack.extend(
                    (current[key], in_exact_branch) for key in reversed(keys) if key in current
                )
        return nodes

    @classmethod
    def _extract_title_from_node(cls, node: dict[str, Any]) -> str:
        """Extract a title directly from a result/instance metadata node."""

        for title in cls._extract_text_values(node.get("title")):
            if title.strip():
                return title.strip()
        return ""

    @classmethod
    def _extract_year_from_node(cls, node: dict[str, Any]) -> int | None:
        """Extract a publication/acceptance year from a metadata node."""

        date_value = node.get("dateofacceptance") or node.get("publicationDate")
        for date_text in cls._extract_text_values(date_value):
            match = re.search(r"(19|20)\d{2}", date_text)
            if match:
                return int(match.group(0))
        return None

    def _extract_selected_metadata(
        self, metadata: dict[str, Any], *, doi: str, match_rank: int
    ) -> tuple[str, int | None]:
        """Extract metadata associated with the URL that was selected.

        A rank-2 URL came from an exact child/instance PID.  Prefer title and
        year fields attached to that same branch, then fill missing fields
        from the deduplicated parent record.  For parent/related URLs, the
        parent remains the only safe bibliographic fallback.
        """

        parent_title = self._extract_title(metadata)
        parent_year = self._extract_year(metadata)
        if match_rank < 2:
            return parent_title, parent_year

        entity = metadata.get("oaf:entity") or {}
        result = entity.get("oaf:result") or {}
        children = result.get("children") or {}
        matching_nodes = self._iter_pid_matching_nodes(children, doi)
        exact_title = ""
        exact_year: int | None = None
        for node in matching_nodes:
            exact_title = exact_title or self._extract_title_from_node(node)
            exact_year = (
                exact_year if exact_year is not None else self._extract_year_from_node(node)
            )
            if exact_title and exact_year is not None:
                break

        return exact_title or parent_title, exact_year if exact_year is not None else parent_year

    @staticmethod
    def _extract_title(metadata: dict[str, Any]) -> str:
        result = (metadata.get("oaf:entity") or {}).get("oaf:result") or {}
        return OpenAireSource._extract_title_from_node(result)

    @staticmethod
    def _extract_year(metadata: dict[str, Any]) -> int | None:
        result = (metadata.get("oaf:entity") or {}).get("oaf:result") or {}
        return OpenAireSource._extract_year_from_node(result)

    @staticmethod
    def _looks_like_pdf_url(url: str) -> bool:
        return looks_like_repository_pdf_url(
            url,
            path_markers=(".pdf", "/article/file", "/servlets/purl/"),
            query_markers=("format=pdf", "type=printable", "filetype=pdf"),
        )
