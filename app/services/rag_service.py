"""
rag_service.py — Enterprise RAG & Vector Engine for DEVAA
──────────────────────────────────────────────────────────
Architectural Principles:
  1. Base repository index is IMMUTABLE and read-only.
     - Service-layer write protection: attempts to mutate throw ImmutableCollectionError.
     - Thread-safe, cached by (repo_url, branch, commit_sha), shared across concurrent workflows.
  2. Workflow overlay is MUTABLE and ISOLATED per workflow (wf_{workflow_id}_{story_id}).
     - Stores developer's modified/created files and deterministic deleted-file tombstones.
  3. Precedence in Hybrid Retrieval: Overlay > Base.
     - Any file modified in the overlay completely suppresses its counterpart in the Base index.
     - Tombstoned files are deterministically excluded (no dependence on semantic distance).
  4. Vector DB Provider Strategy (`VECTOR_DB_PROVIDER` via `VectorDBFactory`):
     - `DEFAULT` / `CHROMA`: local persisted ChromaDB inside the codebase (`./chroma_db`).
     - `AWS`: OpenSearch Vector Search or S3-backed Chroma (`AWS_OPENSEARCH_ENDPOINT` / S3 bucket).
     - `AZURE`: Azure AI Search (`AZURE_SEARCH_ENDPOINT`, `AZURE_SEARCH_API_KEY`).
  5. Embedding Provider Strategy (`EMBEDDING_PROVIDER`):
     - Default (`huggingface` + `all-MiniLM-L6-v2`) preserves exact existing collection names.
     - Alternate models (`ollama`, `gemini`, `openai`, custom HF) isolate into model-scoped collections.
"""

import os
import re
import hashlib
import logging
import subprocess
from datetime import datetime
from typing import List, Dict, Any, Optional, Set, Tuple

import requests

from app.services.storage.base import cfg_val as _cfg
from app.services.vectordb import (
    VectorDBFactory,
    AzureSearchVectorClient,
    AzureSearchVectorCollection,
    OpenSearchVectorClient,
    OpenSearchVectorCollection,
    resolve_local_chroma_dir,
)

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_PROVIDER = "huggingface"
DEFAULT_EMBEDDING_MODEL = "all-MiniLM-L6-v2"


class ImmutableCollectionError(Exception):
    """Raised when an operation attempts to mutate a sealed, immutable Base collection."""
    pass


def _cfg_bool(key: str, default: bool = False) -> bool:
    val = _cfg(key, default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _cfg_int(key: str, default: int) -> int:
    val = _cfg(key, default)
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def resolve_embedding_profile(
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> Tuple[str, str]:
    provider = (
        provider_override
        or _cfg("EMBEDDING_PROVIDER", DEFAULT_EMBEDDING_PROVIDER)
        or DEFAULT_EMBEDDING_PROVIDER
    ).strip().lower()
    if model_override:
        return provider, model_override.strip()
    if provider == "ollama":
        return provider, str(_cfg("OLLAMA_EMBEDDING_MODEL", "nomic-embed-text")).strip()
    if provider == "gemini":
        return provider, str(_cfg("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")).strip()
    if provider == "openai":
        return provider, str(_cfg("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")).strip()
    return provider, str(_cfg("EMBEDDING_MODEL_NAME", DEFAULT_EMBEDDING_MODEL)).strip()


def is_default_embedding_profile(provider: str, model: str) -> bool:
    return (provider or "").strip().lower() == DEFAULT_EMBEDDING_PROVIDER and (model or "").strip() == DEFAULT_EMBEDDING_MODEL


def embedding_scope_suffix(provider: str, model: str) -> str:
    if is_default_embedding_profile(provider, model):
        return ""
    return hashlib.sha256(f"{provider.strip().lower()}:{model.strip()}".encode("utf-8")).hexdigest()[:6]


class ConfigurableEmbeddingFunction:
    """ChromaDB-compatible EmbeddingFunction for `huggingface`, `ollama`, `gemini`, `openai`."""

    def __init__(self, provider: str, model: str):
        self.provider = (provider or DEFAULT_EMBEDDING_PROVIDER).strip().lower()
        self.model = (model or DEFAULT_EMBEDDING_MODEL).strip()
        self._hf_model = None

    def name(self) -> str:
        return f"devaa:{self.provider}:{self.model}"

    def embed_query(self, input: Any) -> List[List[float]]:
        texts = [input] if isinstance(input, str) else list(input)
        return self.__call__(texts)

    def embed_documents(self, input: List[str]) -> List[List[float]]:
        return self.__call__(list(input))

    def __call__(self, input: Any) -> List[List[float]]:
        texts = [input] if isinstance(input, str) else list(input)
        if not texts:
            return []
        if self.provider == "ollama":
            return self._embed_ollama(texts)
        if self.provider == "gemini":
            return self._embed_gemini(texts)
        if self.provider == "openai":
            return self._embed_openai(texts)
        return self._embed_huggingface(texts)

    def _embed_huggingface(self, texts: List[str]) -> List[List[float]]:
        if self._hf_model is None:
            from sentence_transformers import SentenceTransformer
            self._hf_model = SentenceTransformer(self.model)
        vecs = self._hf_model.encode(texts, show_progress_bar=False)
        return [v.tolist() if hasattr(v, "tolist") else list(v) for v in vecs]

    def _embed_ollama(self, texts: List[str]) -> List[List[float]]:
        from app.services.llm_service import normalize_ollama_urls
        raw_url = str(_cfg("OLLAMA_EMBEDDING_URL", "") or _cfg("LLM_API_URL", "http://localhost:11434")).strip()
        base_url, _, _ = normalize_ollama_urls(raw_url)
        timeout = _cfg_int("LLM_TIMEOUT", 120)

        embed_url = f"{base_url}/api/embed"
        try:
            resp = requests.post(embed_url, json={"model": self.model, "input": texts}, timeout=timeout)
            if resp.status_code not in (404, 405):
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and data.get("embeddings"):
                    return data["embeddings"]
        except requests.RequestException as err:
            logger.debug(f"[Embeddings] Ollama /api/embed unavailable ({err}); trying /api/embeddings fallback.")

        legacy_url = f"{base_url}/api/embeddings"
        results: List[List[float]] = []
        for text in texts:
            resp = requests.post(legacy_url, json={"model": self.model, "prompt": text}, timeout=timeout)
            resp.raise_for_status()
            results.append(resp.json()["embedding"])
        return results

    def _embed_gemini(self, texts: List[str]) -> List[List[float]]:
        api_key = (
            str(_cfg("GEMINI_EMBEDDING_API_KEY", "") or "").strip()
            or str(_cfg("GEMINI_API_KEY", "") or "").strip()
            or str(_cfg("GEMINI_API_KEY_1", "") or "").strip()
        )
        if not api_key:
            raise ValueError("GEMINI_EMBEDDING_API_KEY (or GEMINI_API_KEY) is required for gemini embeddings.")

        model_name = self.model.removeprefix("models/")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:batchEmbedContents?key={api_key}"
        timeout = _cfg_int("LLM_TIMEOUT", 120)
        batch_size = 50
        embeddings: List[List[float]] = []

        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            payload = {
                "requests": [
                    {"model": f"models/{model_name}", "content": {"parts": [{"text": t}]}}
                    for t in batch
                ]
            }
            resp = requests.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            for item in data.get("embeddings", []):
                embeddings.append(item["values"])
        return embeddings

    def _embed_openai(self, texts: List[str]) -> List[List[float]]:
        api_key = (
            str(_cfg("OPENAI_EMBEDDING_API_KEY", "") or "").strip()
            or str(_cfg("OPENAI_API_KEY", "") or "").strip()
        )
        if not api_key:
            raise ValueError("OPENAI_EMBEDDING_API_KEY (or OPENAI_API_KEY) is required for openai embeddings.")

        base_url = (str(_cfg("OPENAI_BASE_URL", "") or "").strip() or "https://api.openai.com/v1").rstrip("/")
        url = f"{base_url}/embeddings"
        timeout = _cfg_int("LLM_TIMEOUT", 120)
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        batch_size = 100
        embeddings: List[List[float]] = []

        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            resp = requests.post(url, headers=headers, json={"model": self.model, "input": batch}, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
            for item in items:
                embeddings.append(item["embedding"])
        return embeddings


class RagService:
    _instance: Optional["RagService"] = None
    _reranker_cache: Dict[str, Any] = {}

    def __init__(self, persist_dir: Optional[str] = None, vector_provider_override: Optional[str] = None):
        self._vector_provider = VectorDBFactory.get_provider(
            provider_override=vector_provider_override,
            persist_dir=persist_dir,
        )
        self.vector_db_provider = self._vector_provider.provider_name
        self.persist_dir = getattr(self._vector_provider, "persist_dir", resolve_local_chroma_dir(persist_dir))
        self.client = self._vector_provider.get_client()
        self._sealed_collections: Set[str] = set()
        logger.info(f"[RagService] Initialized Vector DB provider '{self.vector_db_provider}'")

    @classmethod
    def get_instance(cls, persist_dir: Optional[str] = None) -> "RagService":
        if cls._instance is None:
            cls._instance = cls(persist_dir=persist_dir)
        return cls._instance

    def _get_embedding_function(
        self,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Optional[ConfigurableEmbeddingFunction]:
        provider, model = resolve_embedding_profile(provider_override, model_override)
        if is_default_embedding_profile(provider, model) and self.vector_db_provider in ("DEFAULT", "CHROMA"):
            return None
        return ConfigurableEmbeddingFunction(provider=provider, model=model)

    def get_collection(self, collection_name: str):
        ef = self._get_embedding_function()
        if ef is not None:
            return self.client.get_collection(name=collection_name, embedding_function=ef)
        return self.client.get_collection(name=collection_name)

    def get_or_create_collection(self, collection_name: str, metadata: Optional[Dict[str, Any]] = None):
        ef = self._get_embedding_function()
        kwargs: Dict[str, Any] = {"name": collection_name}
        if metadata:
            kwargs["metadata"] = metadata
        if ef is not None:
            kwargs["embedding_function"] = ef
        return self.client.get_or_create_collection(**kwargs)

    # ── Deterministic Naming & Hashes ───────────────────────────────

    @staticmethod
    def build_base_collection_name(
        repo_url: str,
        branch: str,
        commit_sha: str,
        embedding_provider: Optional[str] = None,
        embedding_model: Optional[str] = None,
    ) -> str:
        repo_hash = hashlib.sha256(repo_url.strip().lower().encode("utf-8")).hexdigest()[:8]
        branch_clean = re.sub(r'[^a-zA-Z0-9]', '', branch.strip())[:10] or "main"
        branch_hash = hashlib.sha256(branch.strip().encode("utf-8")).hexdigest()[:6]
        short_sha = commit_sha.strip().lower()[:8]

        provider, model = resolve_embedding_profile(embedding_provider, embedding_model)
        suffix = embedding_scope_suffix(provider, model)
        if suffix:
            name = f"base_{repo_hash}_{branch_clean[:6]}_{branch_hash}_{short_sha}_{suffix}"
        else:
            name = f"base_{repo_hash}_{branch_clean}_{branch_hash}_{short_sha}"
        return name[:63]

    @staticmethod
    def build_overlay_collection_name(
        workflow_id: int,
        story_id: int,
        embedding_provider: Optional[str] = None,
        embedding_model: Optional[str] = None,
    ) -> str:
        provider, model = resolve_embedding_profile(embedding_provider, embedding_model)
        suffix = embedding_scope_suffix(provider, model)
        if suffix:
            return f"wf_{workflow_id}_{story_id}_{suffix}"[:63]
        return f"wf_{workflow_id}_{story_id}"

    @staticmethod
    def build_reference_collection_name(
        story_id: int,
        embedding_provider: Optional[str] = None,
        embedding_model: Optional[str] = None,
    ) -> str:
        provider, model = resolve_embedding_profile(embedding_provider, embedding_model)
        suffix = embedding_scope_suffix(provider, model)
        if suffix:
            return f"story_refs_{story_id}_{suffix}"[:63]
        return f"story_refs_{story_id}"

    # ── Git Inspection & Workspace ──────────────────────────────────

    @staticmethod
    def get_repo_metadata(repo_dir: str) -> Dict[str, str]:
        try:
            full_sha = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=repo_dir, text=True, stderr=subprocess.DEVNULL
            ).strip()
            short_sha = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=repo_dir, text=True, stderr=subprocess.DEVNULL
            ).strip()
            branch = subprocess.check_output(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=repo_dir, text=True, stderr=subprocess.DEVNULL
            ).strip()
            return {"full_commit_sha": full_sha, "short_commit_sha": short_sha, "branch": branch}
        except Exception as e:
            logger.warning(f"[RagService] Failed to read git metadata from {repo_dir}: {e}")
            fallback_hash = hashlib.sha256(str(datetime.utcnow()).encode()).hexdigest()
            return {"full_commit_sha": fallback_hash, "short_commit_sha": fallback_hash[:8], "branch": "main"}

    # ── Scanning & Chunking ────────────────────────────────────────

    IGNORE_DIRS = {
        '.git', 'node_modules', 'venv', '.venv', '__pycache__',
        '.pytest_cache', '.idea', '.vscode', 'dist', 'build', '.next',
        '.coverage', 'coverage', 'htmlcov'
    }

    SUPPORTED_EXTENSIONS = (
        '.py', '.js', '.jsx', '.ts', '.tsx', '.html', '.css',
        '.json', '.sql', '.md', '.yaml', '.yml', '.txt', '.sh'
    )

    IGNORE_FILES = {
        'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml',
        'poetry.lock', 'Pipfile.lock', 'Cargo.lock'
    }

    @classmethod
    def scan_and_load_documents(cls, repo_dir: str) -> List[Dict[str, Any]]:
        documents = []
        if not os.path.exists(repo_dir):
            return documents

        for root, dirs, files in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in cls.IGNORE_DIRS and not d.startswith('.')]

            for file in files:
                if file in cls.IGNORE_FILES or not file.endswith(cls.SUPPORTED_EXTENSIONS):
                    continue

                abs_path = os.path.join(root, file)
                rel_path = os.path.relpath(abs_path, repo_dir).replace('\\', '/')

                try:
                    if os.path.getsize(abs_path) > 300 * 1024:
                        continue
                except OSError:
                    continue

                content = None
                for enc in ('utf-8', 'latin-1'):
                    try:
                        with open(abs_path, 'r', encoding=enc) as f:
                            content = f.read()
                        break
                    except Exception:
                        continue

                if content is not None and content.strip():
                    lines = content.splitlines()
                    documents.append({
                        "file_path": rel_path,
                        "content": content,
                        "total_lines": len(lines),
                        "ext": os.path.splitext(file)[1].lower()
                    })

        logger.info(f"[RagService] Scanned {len(documents)} eligible source files in '{repo_dir}'")
        return documents

    @classmethod
    def _llm_chunk_document(
        cls,
        file_path: str,
        content: str,
        chunk_size: int,
    ) -> Optional[List[Dict[str, Any]]]:
        chunk_url = str(_cfg("CHUNKING_API_URL", "") or _cfg("LLM_API_URL", "") or "").strip()
        chunk_model = str(_cfg("CHUNKING_MODEL", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
        chunk_timeout = _cfg_int("CHUNKING_TIMEOUT", 60)
        if not chunk_url:
            return None

        lines = content.splitlines(keepends=True)
        if not lines:
            return []

        numbered_lines = "\n".join(f"{idx + 1}: {line.rstrip()}" for idx, line in enumerate(lines[:400]))
        prompt = (
            f"Split the following file `{file_path}` (total {len(lines)} lines) into logical semantic code/text chunks "
            f"(roughly <= {chunk_size} characters each) without skipping any lines.\n"
            'Respond ONLY with JSON: {"chunks": [{"start_line": 1, "end_line": 25}, ...]}\n\n'
            f"{numbered_lines}"
        )
        try:
            from app.services.llm_service import LLMService
            from app.utils.json_utils import parse_llm_json
            raw = LLMService._call_local(
                prompt=prompt,
                system_instruction="You are a code chunking assistant. Respond ONLY with valid JSON.",
                expect_json=True,
                temperature=0.0,
                api_url_override=chunk_url,
                model_override=chunk_model,
                timeout_override=chunk_timeout,
            )
            parsed = parse_llm_json(raw)
            spans = parsed.get("chunks") if isinstance(parsed, dict) else None
            if not isinstance(spans, list) or not spans:
                return None

            chunks = []
            max_line = len(lines)
            for span in spans:
                if not isinstance(span, dict):
                    continue
                s_line = max(1, int(span.get("start_line", 1)))
                e_line = min(max_line, int(span.get("end_line", s_line)))
                if e_line < s_line:
                    continue
                chunk_text = "".join(lines[s_line - 1:e_line]).strip()
                if chunk_text:
                    chunks.append({
                        "text": chunk_text,
                        "file_path": file_path,
                        "start_line": s_line,
                        "end_line": e_line,
                        "chunk_index": len(chunks),
                    })
            return chunks if chunks else None
        except Exception as err:
            logger.warning(f"[RagService] LLM chunking failed for '{file_path}' ({err}); falling back to deterministic splitting.")
            return None

    @staticmethod
    def chunk_document(
        file_path: str,
        content: str,
        chunk_size: Optional[int] = None,
        overlap: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        eff_chunk_size = chunk_size if chunk_size is not None else _cfg_int("RAG_CHUNK_SIZE", 800)
        eff_overlap = overlap if overlap is not None else _cfg_int("RAG_CHUNK_OVERLAP", 120)

        if _cfg_bool("ENABLE_LLM_CHUNKING", False):
            llm_chunks = RagService._llm_chunk_document(file_path, content, eff_chunk_size)
            if llm_chunks:
                return llm_chunks

        chunks = []
        lines = content.splitlines(keepends=True)
        if not lines:
            return chunks

        line_count = len(lines)
        start_idx = 0

        while start_idx < line_count:
            curr_chars = 0
            end_idx = start_idx
            chunk_lines = []

            while end_idx < line_count and curr_chars < eff_chunk_size:
                line_str = lines[end_idx]
                chunk_lines.append(line_str)
                curr_chars += len(line_str)
                end_idx += 1

            chunk_text = "".join(chunk_lines).strip()
            if chunk_text:
                chunks.append({
                    "text": chunk_text,
                    "file_path": file_path,
                    "start_line": start_idx + 1,
                    "end_line": end_idx,
                    "chunk_index": len(chunks)
                })

            if end_idx >= line_count:
                break

            overlap_chars = 0
            step_back = 0
            while end_idx - 1 - step_back > start_idx and overlap_chars < eff_overlap:
                overlap_chars += len(lines[end_idx - 1 - step_back])
                step_back += 1

            start_idx = max(start_idx + 1, end_idx - step_back)

        return chunks

    # ── Service-Layer Write Protection ──────────────────────────────

    def _assert_mutable(self, collection_name: str) -> None:
        if collection_name.startswith("base_"):
            if collection_name in self._sealed_collections:
                raise ImmutableCollectionError(
                    f"[RagService] Write rejected: Base collection '{collection_name}' is sealed and IMMUTABLE."
                )
            try:
                col = self.get_collection(collection_name)
                if col.metadata and col.metadata.get("is_sealed"):
                    self._sealed_collections.add(collection_name)
                    raise ImmutableCollectionError(
                        f"[RagService] Write rejected: Base collection '{collection_name}' is sealed and IMMUTABLE."
                    )
            except ImmutableCollectionError:
                raise
            except Exception:
                pass

    # ── Base Index Management (Immutable) ───────────────────────────

    def ensure_base_index(
        self,
        repo_url: str,
        branch: str,
        commit_sha: str,
        repo_dir: str,
        embedding_model: Optional[str] = None,
        embedding_version: Optional[str] = None,
    ):
        provider, active_model = resolve_embedding_profile(model_override=embedding_model)
        eff_version = embedding_version or str(_cfg("EMBEDDING_MODEL_VERSION", "v1.0"))
        collection_name = self.build_base_collection_name(
            repo_url, branch, commit_sha, embedding_provider=provider, embedding_model=active_model
        )

        try:
            col = self.get_collection(collection_name)
            if col.count() > 0:
                self._sealed_collections.add(collection_name)
                logger.info(
                    f"[RagService] Index Exists? YES -> Cache HIT for base collection '{collection_name}' "
                    f"({col.count()} chunks). Bypassing ingestion."
                )
                return col
        except Exception:
            pass

        logger.info(
            f"[RagService] Index Exists? NO -> Creating Base collection '{collection_name}' "
            f"(vector={self.vector_db_provider}, embedding={provider}:{active_model})..."
        )
        col = self.get_or_create_collection(
            collection_name,
            metadata={
                "repo_url": repo_url,
                "branch": branch,
                "full_commit_sha": commit_sha,
                "embedding_provider": provider,
                "embedding_model": active_model,
                "embedding_version": eff_version,
                "indexed_at": datetime.utcnow().isoformat(),
                "is_base": True,
                "is_sealed": False
            }
        )

        docs = self.scan_and_load_documents(repo_dir)
        all_chunks = []
        for doc in docs:
            all_chunks.extend(self.chunk_document(doc["file_path"], doc["content"]))

        if all_chunks:
            batch_size = 100
            for i in range(0, len(all_chunks), batch_size):
                batch = all_chunks[i:i + batch_size]
                ids = [f"{c['file_path']}:{c['start_line']}-{c['end_line']}:{c['chunk_index']}" for c in batch]
                texts = [c['text'] for c in batch]
                metadatas = [{
                    "file_path": c['file_path'],
                    "start_line": c['start_line'],
                    "end_line": c['end_line'],
                    "chunk_index": c['chunk_index'],
                    "is_base": True,
                    "is_tombstone": False
                } for c in batch]
                col.add(documents=texts, ids=ids, metadatas=metadatas)

            logger.info(f"[RagService] Successfully ingested {len(all_chunks)} chunks into Base index '{collection_name}'")

        self._sealed_collections.add(collection_name)
        col.modify(metadata={
            "repo_url": repo_url,
            "branch": branch,
            "full_commit_sha": commit_sha,
            "embedding_provider": provider,
            "embedding_model": active_model,
            "embedding_version": eff_version,
            "indexed_at": datetime.utcnow().isoformat(),
            "is_base": True,
            "is_sealed": True
        })
        self._vector_provider.sync_after_write(collection_name)
        logger.info(f"[RagService] Base collection '{collection_name}' is now SEALED and IMMUTABLE.")
        return col

    # ── Workflow Overlay Management (Mutable & Isolated) ────────────

    def get_workflow_overlay(self, workflow_id: int, story_id: int):
        provider, active_model = resolve_embedding_profile()
        col_name = self.build_overlay_collection_name(
            workflow_id, story_id, embedding_provider=provider, embedding_model=active_model
        )
        return self.get_or_create_collection(
            col_name,
            metadata={
                "workflow_id": workflow_id,
                "story_id": story_id,
                "embedding_provider": provider,
                "embedding_model": active_model,
                "is_overlay": True,
                "created_at": datetime.utcnow().isoformat()
            }
        )

    def record_workflow_changes(
        self,
        overlay_col,
        workspace_repo_dir: str,
        changes: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        updated_files = []
        tombstoned_files = []

        for change in changes:
            file_path = change.get('file', '').replace('\\', '/')
            action = change.get('action', 'modify').lower()
            if not file_path:
                continue

            try:
                existing = overlay_col.get(where={"file_path": file_path})
                if existing and existing.get("ids"):
                    overlay_col.delete(ids=existing["ids"])
            except Exception as e:
                logger.debug(f"[RagService] Error clearing previous overlay chunks for {file_path}: {e}")

            if action in ('create', 'modify'):
                content = change.get('full_content') or change.get('code_snippet') or ''
                abs_path = os.path.join(workspace_repo_dir, file_path)
                if not content and os.path.exists(abs_path):
                    try:
                        with open(abs_path, 'r', encoding='utf-8') as f:
                            content = f.read()
                    except Exception:
                        pass

                if content:
                    chunks = self.chunk_document(file_path, content)
                    if chunks:
                        ids = [f"wf:{c['file_path']}:{c['start_line']}-{c['end_line']}:{c['chunk_index']}" for c in chunks]
                        texts = [c['text'] for c in chunks]
                        metadatas = [{
                            "file_path": c['file_path'],
                            "start_line": c['start_line'],
                            "end_line": c['end_line'],
                            "chunk_index": c['chunk_index'],
                            "is_base": False,
                            "is_tombstone": False,
                            "action": action
                        } for c in chunks]
                        overlay_col.add(documents=texts, ids=ids, metadatas=metadatas)
                        updated_files.append(file_path)

            elif action == 'delete':
                tombstone_id = f"tombstone:{file_path}"
                overlay_col.add(
                    documents=[f"[FILE_DELETED: {file_path}]"],
                    ids=[tombstone_id],
                    metadatas=[{
                        "file_path": file_path,
                        "is_base": False,
                        "is_tombstone": True,
                        "action": "delete"
                    }]
                )
                tombstoned_files.append(file_path)

        self._vector_provider.sync_after_write(overlay_col.name)
        logger.info(
            f"[RagService] Recorded changes in overlay '{overlay_col.name}': "
            f"{len(updated_files)} updated, {len(tombstoned_files)} tombstoned."
        )
        return {"updated_files": updated_files, "tombstoned_files": tombstoned_files}

    # ── Optional Reranking (Preserves Overlay > Base Precedence) ────

    @classmethod
    def _rerank_group(cls, query_text: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if len(items) <= 1 or not _cfg_bool("ENABLE_RERANKER", False):
            return items
        model_name = str(_cfg("RERANKER_MODEL", "BAAI/bge-reranker-base") or "BAAI/bge-reranker-base").strip()
        try:
            reranker = cls._reranker_cache.get(model_name)
            if reranker is None:
                from sentence_transformers import CrossEncoder
                reranker = CrossEncoder(model_name)
                cls._reranker_cache[model_name] = reranker
            pairs = [(query_text, it.get("code", "")) for it in items]
            scores = reranker.predict(pairs)
            scored = sorted(zip(scores, items), key=lambda x: float(x[0]), reverse=True)
            return [it for _, it in scored]
        except Exception as err:
            logger.warning(f"[RagService] Reranker '{model_name}' skipped ({err}); keeping vector order.")
            return items

    # ── Hybrid Retrieval: Overlay > Base Precedence ──────────────────

    def _run_collection_query(self, col, query_text: str, n_results: int, where: Optional[Dict[str, Any]] = None):
        kwargs: Dict[str, Any] = {"n_results": n_results}
        if where:
            kwargs["where"] = where
        ef = self._get_embedding_function()
        if ef is not None:
            kwargs["query_embeddings"] = [ef([query_text])[0]]
        else:
            kwargs["query_texts"] = [query_text]
        return col.query(**kwargs)

    def query_hybrid_rag(
        self,
        base_col: Optional[Any],
        overlay_col: Optional[Any],
        query_text: str,
        n_results: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        eff_n_results = n_results if n_results is not None else _cfg_int("RAG_TOP_K", 6)
        use_reranker = _cfg_bool("ENABLE_RERANKER", False)
        rerank_top_k = _cfg_int("RERANK_TOP_K", eff_n_results)
        fetch_k = max(eff_n_results, rerank_top_k * 2) if use_reranker else eff_n_results

        modified_paths: Set[str] = set()
        tombstone_paths: Set[str] = set()
        overlay_results: List[Dict[str, Any]] = []

        if overlay_col and overlay_col.count() > 0:
            try:
                all_meta = overlay_col.get(include=["metadatas"])
                if all_meta and all_meta.get("metadatas"):
                    for m in all_meta["metadatas"]:
                        fp = m.get("file_path")
                        if not fp:
                            continue
                        if m.get("is_tombstone"):
                            tombstone_paths.add(fp)
                        else:
                            modified_paths.add(fp)
            except Exception as e:
                logger.warning(f"[RagService] Error reading overlay metadata: {e}")

            try:
                overlay_count = overlay_col.count()
                k_overlay = min(fetch_k, overlay_count)
                if k_overlay > 0:
                    q_res = self._run_collection_query(
                        overlay_col, query_text=query_text, n_results=k_overlay, where={"is_tombstone": False}
                    )
                    if q_res and q_res.get("documents") and q_res["documents"][0]:
                        docs = q_res["documents"][0]
                        metas = q_res["metadatas"][0] if q_res.get("metadatas") else [{}] * len(docs)
                        for doc, meta in zip(docs, metas):
                            overlay_results.append({
                                "file_path": meta.get("file_path", "unknown"),
                                "start_line": meta.get("start_line", 1),
                                "end_line": meta.get("end_line", 1),
                                "code": doc,
                                "source": "workflow_overlay"
                            })
            except Exception as e:
                logger.warning(f"[RagService] Overlay query error: {e}")

        base_results: List[Dict[str, Any]] = []
        suppressed_paths = modified_paths | tombstone_paths

        if base_col and base_col.count() > 0:
            try:
                k_base = min(fetch_k * 2, base_col.count())
                q_res = self._run_collection_query(base_col, query_text=query_text, n_results=k_base)
                if q_res and q_res.get("documents") and q_res["documents"][0]:
                    docs = q_res["documents"][0]
                    metas = q_res["metadatas"][0] if q_res.get("metadatas") else [{}] * len(docs)
                    for doc, meta in zip(docs, metas):
                        fp = meta.get("file_path", "")
                        if fp in suppressed_paths:
                            continue
                        base_results.append({
                            "file_path": fp,
                            "start_line": meta.get("start_line", 1),
                            "end_line": meta.get("end_line", 1),
                            "code": doc,
                            "source": "immutable_base"
                        })
            except Exception as e:
                logger.warning(f"[RagService] Base query error: {e}")

        if use_reranker:
            overlay_results = self._rerank_group(query_text, overlay_results)
            base_results = self._rerank_group(query_text, base_results)

        merged = []
        seen_chunks: Set[str] = set()
        for item in overlay_results + base_results:
            key = f"{item['file_path']}:{item['start_line']}-{item['end_line']}"
            if key not in seen_chunks:
                seen_chunks.add(key)
                merged.append(item)

        final_k = rerank_top_k if use_reranker and n_results is None else eff_n_results
        return merged[:final_k]

    def purge_workflow_overlay(self, workflow_id: int, story_id: int) -> bool:
        provider, active_model = resolve_embedding_profile()
        col_name = self.build_overlay_collection_name(
            workflow_id, story_id, embedding_provider=provider, embedding_model=active_model
        )
        try:
            self.client.delete_collection(name=col_name)
            logger.info(f"[RagService] Purged workflow overlay collection '{col_name}'.")
            return True
        except Exception as e:
            logger.debug(f"[RagService] Could not purge overlay '{col_name}' (may not exist): {e}")
            return False
