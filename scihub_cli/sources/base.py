"""Interface shared by paper metadata and download sources."""

from abc import ABC, abstractmethod


class PaperSource(ABC):
    """A provider that can resolve identifiers to paper PDFs."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def can_handle(self, doi: str) -> bool: ...

    @abstractmethod
    def get_pdf_url(self, doi: str) -> str | None: ...

    def get_metadata(self, doi: str) -> dict | None:
        """Return optional bibliographic and open-access metadata."""
        return None

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}: {self.name}>"
