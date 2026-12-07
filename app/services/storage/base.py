"""Abstract base interface for DEVAA Storage providers."""
from abc import ABC, abstractmethod
from typing import Optional


def cfg_val(key: str, default=None):
    import os
    env_v = os.getenv(key)
    if env_v not in (None, ""):
        return env_v
    try:
        from flask import current_app
        v = current_app.config.get(key)
        if v not in (None, ""):
            return v
    except RuntimeError:
        pass
    from app.config.settings import Config
    val = getattr(Config, key, default)
    return default if val in (None, "") else val


class BaseStorageProvider(ABC):
    provider_name: str = "DEFAULT"

    @abstractmethod
    def save_file(
        self,
        file_name: str,
        content_bytes: bytes,
        subfolder: str = "uploads",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> str:
        """Persist bytes and return the resolved storage URI or local file path."""
        raise NotImplementedError

    def read_file(self, location: str) -> Optional[bytes]:
        """Optional read helper for persisted files."""
        return None
