"""Abstract base interface for DEVAA Database providers."""
from abc import ABC, abstractmethod
from typing import Any, Dict


class BaseDBProvider(ABC):
    provider_name: str = "DEFAULT"

    @abstractmethod
    def build_uri(self) -> str:
        """Return the SQLAlchemy database connection URI."""
        raise NotImplementedError

    def get_engine_options(self) -> Dict[str, Any]:
        """Return SQLAlchemy engine options appropriate for this provider."""
        uri = self.build_uri()
        if uri.startswith("sqlite:"):
            return {}
        return {
            "pool_recycle": 280,
            "pool_pre_ping": True,
        }

    def describe(self) -> Dict[str, Any]:
        return {"provider": self.provider_name}
