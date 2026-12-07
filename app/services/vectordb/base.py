"""Abstract base interface for DEVAA Vector DB / Chroma providers."""
from abc import ABC, abstractmethod
from typing import Any


class BaseVectorDBProvider(ABC):
    provider_name: str = "CHROMA"

    @abstractmethod
    def get_client(self) -> Any:
        """Return a Chroma-compatible vector client implementing get/create/delete_collection."""
        raise NotImplementedError

    def sync_after_write(self, collection_name: str) -> None:
        """Optional hook called after sealing Base index or updating Overlay."""
        return None
