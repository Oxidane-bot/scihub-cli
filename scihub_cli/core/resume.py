"""Small, opt-in cache for reusing previously verified local PDFs."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from contextlib import suppress
from dataclasses import dataclass

from ..config.settings import settings


@dataclass(frozen=True)
class ResumeRecord:
    path: str
    size: int


class ResumeCache:
    """Index successful PDFs by a hash of the exact cleaned input string."""

    VERSION = 1
    DIRECTORY = ".scihub-cli-resume"
    _CHUNK_SIZE = 1024 * 1024

    def __init__(self, output_dir: str):
        self.output_dir = os.path.abspath(output_dir)
        self.cache_dir = os.path.join(self.output_dir, self.DIRECTORY)

    @staticmethod
    def _key(identifier: str) -> str:
        return hashlib.sha256(identifier.encode("utf-8", errors="surrogatepass")).hexdigest()

    def _ensure_cache_dir(self) -> bool:
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            return stat.S_ISDIR(os.lstat(self.cache_dir).st_mode)
        except OSError:
            return False

    def lookup(self, identifier: str) -> ResumeRecord | None:
        if not self._ensure_cache_dir():
            return None
        key = self._key(identifier)
        path = os.path.join(self.cache_dir, key + ".json")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return None
            fd = os.open(path, flags)
            with os.fdopen(fd, "rb") as record_file:
                if not stat.S_ISREG(os.fstat(record_file.fileno()).st_mode):
                    return None
                raw = record_file.read(4097)
                if len(raw) > 4096:
                    return None
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, TypeError, RecursionError):
            return None
        if (
            not isinstance(payload, dict)
            or isinstance(payload.get("version"), bool)
            or payload.get("version") != self.VERSION
            or payload.get("key") != key
        ):
            return None

        filename = payload.get("filename")
        size = payload.get("size")
        digest = payload.get("sha256")
        if (
            not isinstance(filename, str)
            or not filename
            or filename in {".", ".."}
            or "\x00" in filename
            or os.path.basename(filename) != filename
            or os.path.splitdrive(filename)[0]
            or ":" in filename
            or "/" in filename
            or "\\" in filename
            or not filename.lower().endswith(".pdf")
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < settings.MIN_FILE_SIZE
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            return None

        pdf_path = os.path.join(self.output_dir, filename)
        validated = self._read_pdf(pdf_path, expected_size=size, expected_digest=digest)
        if validated is None:
            return None
        return ResumeRecord(path=pdf_path, size=validated[0])

    def remember(self, identifier: str, pdf_path: str) -> bool:
        """Atomically save a small record when ``pdf_path`` is a safe local PDF."""
        temp_path = None
        try:
            if os.path.dirname(os.path.abspath(pdf_path)) != self.output_dir:
                return False
            filename = os.path.basename(pdf_path)
            if not filename.lower().endswith(".pdf") or not self._ensure_cache_dir():
                return False
            result = self._read_pdf(pdf_path)
            if result is None:
                return False
            size, digest = result
            key = self._key(identifier)
            payload = {
                "version": self.VERSION,
                "key": key,
                "filename": filename,
                "size": size,
                "sha256": digest,
            }
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.cache_dir, delete=False
            ) as record_file:
                temp_path = record_file.name
                json.dump(payload, record_file, separators=(",", ":"))
                record_file.flush()
                os.fsync(record_file.fileno())
            os.replace(temp_path, os.path.join(self.cache_dir, key + ".json"))
            return True
        except (OSError, ValueError):
            if temp_path is not None:
                with suppress(OSError):
                    os.unlink(temp_path)
            return False

    def _read_pdf(
        self,
        path: str,
        *,
        expected_size: int | None = None,
        expected_digest: str | None = None,
    ) -> tuple[int, str] | None:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return None
            fd = os.open(path, flags)
            with os.fdopen(fd, "rb") as pdf_file:
                info = os.fstat(pdf_file.fileno())
                if not stat.S_ISREG(info.st_mode) or (
                    expected_size is not None and info.st_size != expected_size
                ):
                    return None
                return self._hash_open_file(
                    pdf_file,
                    known_size=info.st_size,
                    expected_digest=expected_digest,
                )
        except (OSError, ValueError):
            return None

    def _hash_open_file(
        self,
        pdf_file,
        *,
        known_size: int | None = None,
        expected_digest: str | None = None,
    ) -> tuple[int, str] | None:
        digest = hashlib.sha256()
        size = 0
        first = b""
        while chunk := pdf_file.read(self._CHUNK_SIZE):
            if not first:
                first = chunk[:4]
            digest.update(chunk)
            size += len(chunk)
        if (
            first != b"%PDF"
            or size < settings.MIN_FILE_SIZE
            or (known_size is not None and size != known_size)
        ):
            return None
        digest_hex = digest.hexdigest()
        if expected_digest is not None and digest_hex != expected_digest:
            return None
        return size, digest_hex
