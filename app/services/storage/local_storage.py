"""Local filesystem storage provider (default inside the DEVAA codebase)."""
import os
import re
from typing import Optional
from app.services.storage.base import BaseStorageProvider, cfg_val


def _backend_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def _resolve_dir(raw_path: str) -> str:
    if os.path.isabs(raw_path):
        return raw_path
    return os.path.abspath(os.path.join(_backend_root(), raw_path))


class LocalStorageProvider(BaseStorageProvider):
    provider_name = "DEFAULT"

    def get_target_dir(
        self,
        subfolder: str = "uploads",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> str:
        clean_sub = (subfolder or "uploads").strip("/\\")
        if clean_sub in ("evidence", "llm_context"):
            base_dir = os.path.join(_backend_root(), clean_sub)
        else:
            upload_path = str(cfg_val("UPLOAD_PATH", "") or "./data/uploads").strip()
            base_dir = _resolve_dir(upload_path)
            if clean_sub and clean_sub != "uploads":
                base_dir = os.path.join(base_dir, clean_sub)
            elif clean_sub == "uploads" and os.path.basename(base_dir.rstrip("/\\")).lower() != "stories":
                # Preserve subfolder separation cleanly
                pass

        if project_id or project_name:
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{project_name or 'proj'}_{project_id or ''}").strip("_")
            if slug:
                base_dir = os.path.join(base_dir, slug)

        os.makedirs(base_dir, exist_ok=True)
        return base_dir

    def save_file(
        self,
        file_name: str,
        content_bytes: bytes,
        subfolder: str = "uploads",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> str:
        target_dir = self.get_target_dir(
            subfolder=subfolder,
            project_id=project_id,
            project_name=project_name,
        )
        local_path = os.path.join(target_dir, file_name)
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as f:
            f.write(content_bytes)
        return local_path

    def read_file(self, location: str) -> Optional[bytes]:
        if location and os.path.isfile(location):
            with open(location, "rb") as f:
                return f.read()
        return None
