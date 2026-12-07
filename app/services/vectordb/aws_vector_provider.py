"""
AWS Vector DB provider (`VECTOR_DB_PROVIDER=AWS`).

Supports two modes controlled purely via `.env`:
  1. AWS OpenSearch Service / Serverless (`AWS_OPENSEARCH_ENDPOINT` set):
     implements `.get()`, `.query()`, `.search()`, `.add()`, `.add_chunks()`,
     `.delete()`, `.delete_document_chunks()`, `.count()`, `.modify()` via SigV4 REST.
  2. S3-Backed Chroma (`AWS_OPENSEARCH_ENDPOINT` empty, `AWS_S3_BUCKET_NAME` set):
     runs PersistentClient locally and syncs sealed collections / snapshots to S3.
"""
import hashlib
import json
import logging
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse
import requests

from app.services.storage.base import cfg_val
from app.services.storage.aws_storage import AWSStorageProvider, sign_aws_v4_headers
from app.services.vectordb.base import BaseVectorDBProvider
from app.services.vectordb.local_chroma_provider import LocalChromaProvider

logger = logging.getLogger(__name__)


class OpenSearchVectorCollection:
    def __init__(
        self,
        name: str,
        endpoint: str,
        index_name: str,
        region: str,
        access_key: str,
        secret_key: str,
        service: str = "es",
        embedding_fn: Optional[Callable[[List[str]], List[List[float]]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.name = name
        self.endpoint = endpoint.rstrip("/")
        self.host = urlparse(self.endpoint).netloc
        self.index_name = index_name
        self.region = region
        self.access_key = access_key
        self.secret_key = secret_key
        self.service = service
        self.embedding_fn = embedding_fn
        self.metadata = metadata or {}

    def _safe_id(self, raw_id: str) -> str:
        return hashlib.sha256(f"{self.name}:{raw_id}".encode("utf-8")).hexdigest()[:40]

    def _request(self, method: str, path: str, body_dict: Optional[Dict[str, Any]] = None, raw_body: Optional[bytes] = None):
        payload = raw_body if raw_body is not None else (json.dumps(body_dict).encode("utf-8") if body_dict is not None else b"")
        canonical_uri = "/" + path.lstrip("/")
        headers = sign_aws_v4_headers(
            method=method,
            host=self.host,
            canonical_uri=canonical_uri,
            canonical_querystring="",
            payload=payload,
            service=self.service,
            region=self.region,
            access_key=self.access_key,
            secret_key=self.secret_key,
            content_type="application/json" if body_dict is not None or raw_body is not None else "",
        )
        resp = requests.request(
            method=method.upper(),
            url=f"{self.endpoint}{canonical_uri}",
            headers=headers,
            data=payload,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def count(self) -> int:
        return len(self.get(include=["metadatas"]).get("ids", []))

    def modify(self, metadata: Optional[Dict[str, Any]] = None) -> None:
        if metadata:
            self.metadata.update(metadata)

    def add(self, documents: List[str], ids: List[str], metadatas: Optional[List[Dict[str, Any]]] = None) -> None:
        metas = metadatas or [{} for _ in documents]
        vectors = self.embedding_fn(documents) if self.embedding_fn else [[] for _ in documents]
        lines = []
        for raw_id, doc, meta, vec in zip(ids, documents, metas, vectors):
            doc_id = self._safe_id(raw_id)
            lines.append(json.dumps({"index": {"_index": self.index_name, "_id": doc_id}}))
            record: Dict[str, Any] = {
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
                record["content_vector"] = vec
            lines.append(json.dumps(record))
        if lines:
            ndjson = ("\n".join(lines) + "\n").encode("utf-8")
            self._request("POST", "/_bulk", raw_body=ndjson)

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

    def _term_filters(self, where: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        filters = [{"term": {"collection_name.keyword": self.name}}]
        if where:
            for k, v in where.items():
                field = k if isinstance(v, bool) else f"{k}.keyword"
                filters.append({"term": {field: v}})
        return filters

    def get(self, ids: Optional[List[str]] = None, where: Optional[Dict[str, Any]] = None, include: Optional[List[str]] = None) -> Dict[str, Any]:
        data = self._request(
            "POST",
            f"/{self.index_name}/_search",
            body_dict={"size": 1000, "query": {"bool": {"filter": self._term_filters(where)}}},
        )
        hits = (data.get("hits") or {}).get("hits") or []
        out_ids, out_docs, out_metas = [], [], []
        for h in hits:
            src = h.get("_source") or {}
            doc_id = h.get("_id")
            raw_id = src.get("raw_id") or doc_id
            if ids and raw_id not in ids and doc_id not in ids:
                continue
            out_ids.append(doc_id)
            out_docs.append(src.get("content", ""))
            try:
                meta = json.loads(src.get("metadata_json") or "{}")
            except Exception:
                meta = {}
            out_metas.append(meta or {
                "file_path": src.get("file_path", ""),
                "start_line": src.get("start_line", 1),
                "end_line": src.get("end_line", 1),
                "is_tombstone": src.get("is_tombstone", False),
            })
        return {"ids": out_ids, "documents": out_docs, "metadatas": out_metas}

    def query(
        self,
        query_texts: Optional[List[str]] = None,
        query_embeddings: Optional[List[List[float]]] = None,
        n_results: int = 6,
        where: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        search_text = query_texts[0] if query_texts else "*"
        vec = query_embeddings[0] if query_embeddings else (
            self.embedding_fn([search_text])[0] if (self.embedding_fn and search_text != "*") else None
        )
        filters = self._term_filters(where)
        if vec:
            q_body = {
                "size": max(1, int(n_results)),
                "query": {
                    "bool": {
                        "filter": filters,
                        "must": [{"knn": {"content_vector": {"vector": vec, "k": max(1, int(n_results))}}}],
                    }
                },
            }
        else:
            q_body = {
                "size": max(1, int(n_results)),
                "query": {
                    "bool": {
                        "filter": filters,
                        "must": [{"match": {"content": search_text}}] if search_text != "*" else [{"match_all": {}}],
                    }
                },
            }
        data = self._request("POST", f"/{self.index_name}/_search", body_dict=q_body)
        hits = (data.get("hits") or {}).get("hits") or []
        ids, docs, metas = [], [], []
        for h in hits:
            src = h.get("_source") or {}
            ids.append(h.get("_id"))
            docs.append(src.get("content", ""))
            try:
                meta = json.loads(src.get("metadata_json") or "{}")
            except Exception:
                meta = {}
            metas.append(meta or {
                "file_path": src.get("file_path", ""),
                "start_line": src.get("start_line", 1),
                "end_line": src.get("end_line", 1),
                "is_tombstone": src.get("is_tombstone", False),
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
        lines = [json.dumps({"delete": {"_index": self.index_name, "_id": did}}) for did in target_ids]
        self._request("POST", "/_bulk", raw_body=("\n".join(lines) + "\n").encode("utf-8"))

    def delete_document_chunks(self, file_path: str) -> None:
        self.delete(where={"file_path": file_path})


class OpenSearchVectorClient:
    def __init__(
        self,
        endpoint: str,
        index_name: str,
        region: str,
        access_key: str,
        secret_key: str,
        service: str = "es",
    ):
        self.endpoint = endpoint.rstrip("/")
        self.index_name = index_name
        self.region = region
        self.access_key = access_key
        self.secret_key = secret_key
        self.service = service
        self._collections: Dict[str, OpenSearchVectorCollection] = {}

    def get_or_create_collection(self, name: str, metadata: Optional[Dict[str, Any]] = None, embedding_function: Any = None):
        col = self._collections.get(name)
        if col is None:
            col = OpenSearchVectorCollection(
                name=name,
                endpoint=self.endpoint,
                index_name=self.index_name,
                region=self.region,
                access_key=self.access_key,
                secret_key=self.secret_key,
                service=self.service,
                embedding_fn=embedding_function,
                metadata=metadata or {},
            )
            self._collections[name] = col
        elif metadata:
            col.metadata.update(metadata)
        return col

    def create_collection(self, name: str, metadata: Optional[Dict[str, Any]] = None, embedding_function: Any = None):
        return self.get_or_create_collection(name=name, metadata=metadata, embedding_function=embedding_function)

    def get_collection(self, name: str, embedding_function: Any = None):
        return self.get_or_create_collection(name=name, embedding_function=embedding_function)

    def delete_collection(self, name: str) -> None:
        col = self.get_collection(name)
        ids = col.get().get("ids", [])
        if ids:
            col.delete(ids=ids)
        self._collections.pop(name, None)


class AWSVectorProvider(BaseVectorDBProvider):
    """
    AWS Vector DB Provider:
      - Uses OpenSearchVectorClient when `AWS_OPENSEARCH_ENDPOINT` is configured.
      - Otherwise uses local ChromaDB with S3 snapshot sync (`AWS_CHROMA_S3_FOLDER` inside S3 bucket).
    """
    provider_name = "AWS"

    def __init__(self):
        endpoint = str(cfg_val("AWS_OPENSEARCH_ENDPOINT", "") or "").strip()
        region = str(cfg_val("AWS_DEFAULT_REGION", "") or cfg_val("AWS_REGION", "us-east-1") or "us-east-1").strip()
        access_key = str(cfg_val("AWS_ACCESS_KEY_ID", "") or "").strip()
        secret_key = str(cfg_val("AWS_SECRET_ACCESS_KEY", "") or "").strip()
        index_name = str(cfg_val("AWS_OPENSEARCH_INDEX_NAME", "devaa-rag-index") or "devaa-rag-index").strip()
        service = str(cfg_val("AWS_OPENSEARCH_SERVICE", "es") or "es").strip()

        if endpoint:
            self._mode = "opensearch"
            self._client = OpenSearchVectorClient(
                endpoint=endpoint,
                index_name=index_name,
                region=region,
                access_key=access_key,
                secret_key=secret_key,
                service=service,
            )
        else:
            self._mode = "s3_chroma"
            self._local = LocalChromaProvider()
            self._client = self._local.get_client()
            self._s3 = AWSStorageProvider()

    def get_client(self):
        return self._client

    def sync_after_write(self, collection_name: str) -> None:
        if self._mode != "s3_chroma":
            return
        try:
            col = self._client.get_collection(name=collection_name)
            data = col.get(include=["documents", "metadatas"])
            snapshot = json.dumps({
                "collection_name": collection_name,
                "metadata": getattr(col, "metadata", {}) or {},
                "ids": data.get("ids", []),
                "documents": data.get("documents", []),
                "metadatas": data.get("metadatas", []),
            }).encode("utf-8")
            folder = str(cfg_val("AWS_CHROMA_S3_FOLDER", "chroma_db") or "chroma_db").strip("/")
            self._s3.save_file(f"{collection_name}.json", snapshot, subfolder=folder)
        except Exception as err:
            logger.warning(f"[AWSVectorProvider] S3 Chroma snapshot sync skipped for '{collection_name}': {err}")
