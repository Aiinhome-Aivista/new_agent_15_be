"""Local persistent ChromaDB provider stored inside the DEVAA codebase folder."""
import os
from typing import Optional
import chromadb

from app.services.storage.base import cfg_val
from app.services.vectordb.base import BaseVectorDBProvider


def _backend_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def resolve_local_chroma_dir(persist_dir: Optional[str] = None) -> str:
    if persist_dir:
        return os.path.abspath(persist_dir)
    raw = str(
        cfg_val("CHROMA_PERSIST_DIR", "")
        or cfg_val("CHROMA_PATH", "")
        or "./chroma_db"
    ).strip()
    if os.path.isabs(raw):
        return raw
    return os.path.abspath(os.path.join(_backend_root(), raw))


class LocalChromaProvider(BaseVectorDBProvider):
    provider_name = "CHROMA"

    def __init__(self, persist_dir: Optional[str] = None):
        self.persist_dir = resolve_local_chroma_dir(persist_dir)
        os.makedirs(self.persist_dir, exist_ok=True)
        self._client = chromadb.PersistentClient(path=self.persist_dir)

    def get_client(self):
        return self._client
