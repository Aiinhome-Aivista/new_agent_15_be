"""Azure AI Search Vector DB provider (`VECTOR_DB_PROVIDER=AZURE`)."""
import hashlib
import json
from typing import Any, Dict, List, Optional
import requests

from app.services.storage.base import cfg_val
from app.services.vectordb.base import BaseVectorDBProvider


class AzureSearchVectorCollection:
    """
    Adapter implementing Chroma-compatible + generic Vector DB methods
    (.get, .query, .search, .add, .add_chunks, .delete, .delete_document_chunks, .count, .modify)
    against Azure AI Search REST API.
    """

    def __init__(
        self,
        name: str,
        endpoint: str,
        api_key: str,
        index_name: str,
        api_version: str = "2024-07-01",
        embedding_fn: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.name = name
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key
        self.index_name = index_name
        self.api_version = api_version
        self.embedding_fn = embedding_fn
        self.metadata = metadata or {}
        self._headers = {"api-key": self.api_key, "Content-Type": "application/json"}

    def _safe_id(self, raw_id: str) -> str:
        return hashlib.sha256(f"{self.name}:{raw_id}".encode("utf-8")).hexdigest()[:40]

    def _docs_url(self, action: str) -> str:
        return f"{self.endpoint}/indexes/{self.index_name}/docs/{action}?api-version={self.api_version}"

    def count(self) -> int:
        res = self.get(include=["metadatas"])
        return len(res.get("ids", []))

    def modify(self, metadata: Optional[Dict[str, Any]] = None) -> None:
        if metadata:
            self.metadata.update(metadata)

    def add(
        self,
        documents: List[str],
        ids: List[str],
        metadatas: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        metas = metadatas or [{} for _ in documents]
        vectors = self.embedding_fn(documents) if self.embedding_fn else [[] for _ in documents]
        actions = []
        for raw_id, doc, meta, vec in zip(ids, documents, metas, vectors):
            item = {
                "@search.action": "mergeOrUpload",
                "id": self._safe_id(raw_id),
                "raw_id": raw_id,
                "collection_name": self.name,
                "content": doc,
                "file_path": meta.get("file_path", ""),
                "start_line": int(meta.get("start_line", 1) or 1),
                "end_line": int(meta.get("end_line", 1) or 1),
                "chunk_index": int(meta.get("chunk_index", 0) or 0),
                "is_base": bool(meta.get("is_base", False)),
                "is_tombstone": bool(meta.get("is_tombstone", False)),
                "metadata_json": json.dumps(meta),
            }
            if vec:
                item["content_vector"] = vec
            actions.append(item)

        if actions:
            resp = requests.post(self._docs_url("index"), headers=self._headers, json={"value": actions}, timeout=60)
            resp.raise_for_status()

    def add_chunks(self, chunks: List[Dict[str, Any]], base_metadata: Optional[Dict[str, Any]] = None) -> None:
        texts = [c.get("text", "") for c in chunks]
        ids = [
            c.get("id") or f"{c.get('file_path', 'doc')}:{c.get('start_line', 1)}-{c.get('end_line', 1)}:{c.get('chunk_index', idx)}"
            for idx, c in enumerate(chunks)
        ]
        metas = []
        for idx, c in enumerate(chunks):
            m = dict(base_metadata or {})
            m.update({k: v for k, v in c.items() if k not in ("text", "id")})
            m.setdefault("chunk_index", idx)
            metas.append(m)
        self.add(documents=texts, ids=ids, metadatas=metas)

    def get(
        self,
        ids: Optional[List[str]] = None,
        where: Optional[Dict[str, Any]] = None,
        include: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        filters = [f"collection_name eq '{self.name}'"]
        if where:
            for k, v in where.items():
                if isinstance(v, bool):
                    filters.append(f"{k} eq {'true' if v else 'false'}")
                else:
                    filters.append(f"{k} eq '{v}'")
        payload = {
            "search": "*",
            "filter": " and ".join(filters),
            "top": 1000,
        }
        resp = requests.post(self._docs_url("search"), headers=self._headers, json=payload, timeout=30)
        resp.raise_for_status()
        hits = resp.json().get("value", [])
        out_ids, out_docs, out_metas = [], [], []
        for h in hits:
            raw_id = h.get("raw_id") or h.get("id")
            if ids and raw_id not in ids and h.get("id") not in ids:
                continue
            out_ids.append(h.get("id"))
            out_docs.append(h.get("content", ""))
            try:
                meta = json.loads(h.get("metadata_json") or "{}")
            except Exception:
                meta = {}
            if not meta:
                meta = {
                    "file_path": h.get("file_path", ""),
                    "start_line": h.get("start_line", 1),
                    "end_line": h.get("end_line", 1),
                    "chunk_index": h.get("chunk_index", 0),
                    "is_base": h.get("is_base", False),
                    "is_tombstone": h.get("is_tombstone", False),
                }
            out_metas.append(meta)
        return {"ids": out_ids, "documents": out_docs, "metadatas": out_metas}

    def query(
        self,
        query_texts: Optional[List[str]] = None,
        query_embeddings: Optional[List[List[float]]] = None,
        n_results: int = 6,
        where: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        filters = [f"collection_name eq '{self.name}'"]
        if where:
            for k, v in where.items():
                if isinstance(v, bool):
                    filters.append(f"{k} eq {'true' if v else 'false'}")
                else:
                    filters.append(f"{k} eq '{v}'")
        search_text = query_texts[0] if query_texts else "*"
        payload: Dict[str, Any] = {
            "search": search_text,
            "filter": " and ".join(filters),
            "top": max(1, int(n_results)),
        }
        vec = query_embeddings[0] if query_embeddings else (
            self.embedding_fn([search_text])[0] if (self.embedding_fn and search_text != "*") else None
        )
        if vec:
            payload["vectorQueries"] = [{
                "kind": "vector",
                "vector": vec,
                "fields": "content_vector",
                "k": max(1, int(n_results)),
            }]
        resp = requests.post(self._docs_url("search"), headers=self._headers, json=payload, timeout=30)
        resp.raise_for_status()
        hits = resp.json().get("value", [])
        docs, metas, ids = [], [], []
        for h in hits:
            ids.append(h.get("id"))
            docs.append(h.get("content", ""))
            try:
                meta = json.loads(h.get("metadata_json") or "{}")
            except Exception:
                meta = {}
            metas.append(meta or {
                "file_path": h.get("file_path", ""),
                "start_line": h.get("start_line", 1),
                "end_line": h.get("end_line", 1),
                "is_tombstone": h.get("is_tombstone", False),
            })
        return {"ids": [ids], "documents": [docs], "metadatas": [metas]}

    def search(self, query_text: str, n_results: int = 6, where: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        res = self.query(query_texts=[query_text], n_results=n_results, where=where)
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        return [{"text": d, "metadata": m} for d, m in zip(docs, metas)]

    def delete(self, ids: Optional[List[str]] = None, where: Optional[Dict[str, Any]] = None) -> None:
        target_ids = list(ids or [])
        if where and not target_ids:
            target_ids = self.get(where=where).get("ids", [])
        if not target_ids:
            return
        actions = [{"@search.action": "delete", "id": doc_id} for doc_id in target_ids]
        resp = requests.post(self._docs_url("index"), headers=self._headers, json={"value": actions}, timeout=30)
        resp.raise_for_status()

    def delete_document_chunks(self, file_path: str) -> None:
        self.delete(where={"file_path": file_path})


class AzureSearchVectorClient:
    """Client managing AzureSearchVectorCollection instances for RagService."""

    def __init__(self, endpoint: str, api_key: str, index_name: str, api_version: str = "2024-07-01"):
        if not endpoint or not api_key:
            raise ValueError("AZURE_SEARCH_ENDPOINT and AZURE_SEARCH_API_KEY must be set when VECTOR_DB_PROVIDER=AZURE.")
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key
        self.index_name = index_name
        self.api_version = api_version
        self._collections: Dict[str, AzureSearchVectorCollection] = {}

    def get_or_create_collection(
        self,
        name: str,
        metadata: Optional[Dict[str, Any]] = None,
        embedding_function: Any = None,
    ) -> AzureSearchVectorCollection:
        col = self._collections.get(name)
        if col is None:
            col = AzureSearchVectorCollection(
                name=name,
                endpoint=self.endpoint,
                api_key=self.api_key,
                index_name=self.index_name,
                api_version=self.api_version,
                embedding_fn=embedding_function,
                metadata=metadata or {},
            )
            self._collections[name] = col
        elif metadata:
            col.metadata.update(metadata)
        return col

    def create_collection(
        self,
        name: str,
        metadata: Optional[Dict[str, Any]] = None,
        embedding_function: Any = None,
    ) -> AzureSearchVectorCollection:
        return self.get_or_create_collection(name=name, metadata=metadata, embedding_function=embedding_function)

    def get_collection(self, name: str, embedding_function: Any = None) -> AzureSearchVectorCollection:
        return self.get_or_create_collection(name=name, embedding_function=embedding_function)

    def delete_collection(self, name: str) -> None:
        col = self.get_collection(name)
        existing = col.get()
        if existing.get("ids"):
            col.delete(ids=existing["ids"])
        self._collections.pop(name, None)


class AzureVectorProvider(BaseVectorDBProvider):
    provider_name = "AZURE"

    def __init__(self):
        self._client = AzureSearchVectorClient(
            endpoint=str(cfg_val("AZURE_SEARCH_ENDPOINT", "") or ""),
            api_key=str(cfg_val("AZURE_SEARCH_API_KEY", "") or ""),
            index_name=str(cfg_val("AZURE_SEARCH_INDEX_NAME", "devaa-rag-index") or "devaa-rag-index"),
            api_version=str(cfg_val("AZURE_SEARCH_API_VERSION", "2024-07-01") or "2024-07-01"),
        )

    def get_client(self):
        return self._client
