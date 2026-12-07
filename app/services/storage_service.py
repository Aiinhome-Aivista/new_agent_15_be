"""
StorageService — Facade delegating file persistence via `StorageFactory` (`CLOUD_PROVIDER`).

Supports:
  - `CLOUD_PROVIDER=DEFAULT` (local folders inside the codebase: `./data/uploads`, `evidence/`, `llm_context/`)
  - `CLOUD_PROVIDER=AWS` (AWS S3)
  - `CLOUD_PROVIDER=AZURE` (Azure Blob Storage)
"""
import logging
from typing import Optional

from app.services.storage.factory import StorageFactory
from app.services.storage.local_storage import LocalStorageProvider

logger = logging.getLogger(__name__)


class StorageService:

    @staticmethod
    def get_local_upload_dir(subfolder: str = "stories") -> str:
        return LocalStorageProvider().get_target_dir(subfolder=subfolder)

    @classmethod
    def save_file(
        cls,
        filename: str,
        content: bytes,
        subfolder: str = "stories",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
        keep_local_copy: bool = True,
    ) -> dict:
        """
        Save bytes using `CLOUD_PROVIDER` (`DEFAULT` | `AWS` | `AZURE`),
        falling back cleanly to local storage if cloud persistence fails.
        """
        provider = StorageFactory.get_provider()
        if provider.provider_name in ("AWS", "AZURE"):
            local_path = None
            if keep_local_copy:
                try:
                    local_path = LocalStorageProvider().save_file(
                        filename, content, subfolder=subfolder, project_id=project_id, project_name=project_name
                    )
                except Exception as local_err:
                    logger.debug(f"[StorageService] Optional local copy skipped: {local_err}")
            try:
                cloud_uri = provider.save_file(
                    filename, content, subfolder=subfolder, project_id=project_id, project_name=project_name
                )
                return {
                    "provider": provider.provider_name,
                    "location": cloud_uri,
                    "local_path": local_path,
                }
            except Exception as cloud_err:
                logger.warning(
                    f"[StorageService] {provider.provider_name} upload failed ({cloud_err}); "
                    f"falling back to local storage."
                )

        local_fpath = LocalStorageProvider().save_file(
            filename, content, subfolder=subfolder, project_id=project_id, project_name=project_name
        )
        return {"provider": "DEFAULT", "location": local_fpath, "local_path": local_fpath}


def save_file(
    file_name: str,
    content_bytes: bytes,
    project_id: Optional[str] = None,
    project_name: Optional[str] = None,
    subfolder: str = "uploads",
) -> str:
    """Facade function matching `app.services.storage_service.save_file(...)`."""
    res = StorageService.save_file(
        filename=file_name,
        content=content_bytes,
        subfolder=subfolder,
        project_id=project_id,
        project_name=project_name,
    )
    return res["location"]
