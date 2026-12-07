"""Azure Blob Storage provider (uses azure-storage-blob if installed, else SharedKey REST)."""
import base64
import email.utils
import hashlib
import hmac
from typing import Dict, Optional
from urllib.parse import quote
import requests

from app.services.storage.base import BaseStorageProvider, cfg_val


def _parse_conn_str(conn_str: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in (conn_str or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class AzureStorageProvider(BaseStorageProvider):
    provider_name = "AZURE"

    def _config(self):
        conn_str = str(cfg_val("AZURE_STORAGE_CONNECTION_STRING", "") or "").strip()
        container = str(
            cfg_val("AZURE_CONTAINER_NAME", "")
            or cfg_val("AZURE_STORAGE_CONTAINER", "devaa-uploads")
            or "devaa-uploads"
        ).strip()
        base_folder = str(cfg_val("AZURE_STORAGE_BASE_FOLDER", "") or "").strip().strip("/")
        return conn_str, container, base_folder

    def _build_blob_name(
        self,
        file_name: str,
        subfolder: str,
        project_id: Optional[str],
        project_name: Optional[str],
        base_folder: str,
    ) -> str:
        parts = [p for p in (base_folder, (subfolder or "").strip("/")) if p]
        if project_id or project_name:
            proj_seg = f"{project_name or 'project'}_{project_id or ''}".strip("_")
            if proj_seg:
                parts.append(proj_seg)
        parts.append(file_name.lstrip("/"))
        return "/".join(parts)

    def _shared_key_put(self, conn_str: str, container: str, blob_name: str, content_bytes: bytes) -> None:
        parsed = _parse_conn_str(conn_str)
        account = parsed.get("AccountName", "")
        key_b64 = parsed.get("AccountKey", "")
        suffix = parsed.get("EndpointSuffix", "core.windows.net")
        if not account or not key_b64:
            raise ValueError("Invalid AZURE_STORAGE_CONNECTION_STRING: AccountName/AccountKey missing.")

        x_ms_date = email.utils.formatdate(usegmt=True)
        x_ms_version = "2020-10-02"
        content_len = str(len(content_bytes))
        content_type = "application/octet-stream"
        canonical_resource = f"/{account}/{container}/{blob_name}"

        string_to_sign = "\n".join([
            "PUT",
            "",  # Content-Encoding
            "",  # Content-Language
            content_len,
            "",  # Content-MD5
            content_type,
            "",  # Date
            "",  # If-Modified-Since
            "",  # If-Match
            "",  # If-None-Match
            "",  # If-Unmodified-Since
            "",  # Range
            f"x-ms-blob-type:BlockBlob\nx-ms-date:{x_ms_date}\nx-ms-version:{x_ms_version}",
            canonical_resource,
        ])
        sig = base64.b64encode(
            hmac.new(base64.b64decode(key_b64), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")

        url = f"https://{account}.blob.{suffix}/{quote(container)}/{quote(blob_name, safe='/')}"
        headers = {
            "x-ms-blob-type": "BlockBlob",
            "x-ms-date": x_ms_date,
            "x-ms-version": x_ms_version,
            "Content-Type": content_type,
            "Content-Length": content_len,
            "Authorization": f"SharedKey {account}:{sig}",
        }
        resp = requests.put(url, headers=headers, data=content_bytes, timeout=60)
        resp.raise_for_status()

    def save_file(
        self,
        file_name: str,
        content_bytes: bytes,
        subfolder: str = "uploads",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> str:
        conn_str, container, base_folder = self._config()
        if not conn_str:
            raise ValueError("AZURE_STORAGE_CONNECTION_STRING must be configured for CLOUD_PROVIDER=AZURE.")

        blob_name = self._build_blob_name(file_name, subfolder, project_id, project_name, base_folder)

        try:
            from azure.storage.blob import BlobServiceClient
            client = BlobServiceClient.from_connection_string(conn_str)
            blob_client = client.get_blob_client(container=container, blob=blob_name)
            blob_client.upload_blob(content_bytes, overwrite=True)
            return f"azure://{container}/{blob_name}"
        except ImportError:
            self._shared_key_put(conn_str, container, blob_name, content_bytes)
            return f"azure://{container}/{blob_name}"
