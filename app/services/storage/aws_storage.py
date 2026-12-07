"""AWS S3 Storage provider (uses boto3 when installed, else SigV4 REST via requests)."""
import datetime
import hashlib
import hmac
import logging
from typing import Dict, Optional
from urllib.parse import quote
import requests

from app.services.storage.base import BaseStorageProvider, cfg_val

logger = logging.getLogger(__name__)


def sign_aws_v4_headers(
    method: str,
    host: str,
    canonical_uri: str,
    canonical_querystring: str,
    payload: bytes,
    service: str,
    region: str,
    access_key: str,
    secret_key: str,
    content_type: str = "application/octet-stream",
) -> Dict[str, str]:
    """Generate AWS Signature Version 4 headers using pure stdlib hmac/hashlib."""
    t = datetime.datetime.utcnow()
    amz_date = t.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = t.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers_to_sign = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if content_type:
        headers_to_sign["content-type"] = content_type

    sorted_keys = sorted(headers_to_sign.keys())
    canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join([
        method.upper(),
        canonical_uri,
        canonical_querystring,
        canonical_headers,
        signed_headers,
        payload_hash,
    ])

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])

    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    out = {
        "Authorization": auth_header,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    if content_type:
        out["Content-Type"] = content_type
    return out


class AWSStorageProvider(BaseStorageProvider):
    provider_name = "AWS"

    def _config(self):
        bucket = str(cfg_val("AWS_S3_BUCKET_NAME", "") or cfg_val("AWS_S3_BUCKET", "") or "").strip()
        region = str(cfg_val("AWS_DEFAULT_REGION", "") or cfg_val("AWS_REGION", "us-east-1") or "us-east-1").strip()
        access_key = str(cfg_val("AWS_ACCESS_KEY_ID", "") or "").strip()
        secret_key = str(cfg_val("AWS_SECRET_ACCESS_KEY", "") or "").strip()
        base_folder = str(cfg_val("AWS_S3_BASE_FOLDER", "") or "").strip().strip("/")
        agent_folder = str(cfg_val("AWS_S3_AGENT_FOLDER", "") or "").strip().strip("/")
        return bucket, region, access_key, secret_key, base_folder, agent_folder

    def _build_key(
        self,
        file_name: str,
        subfolder: str,
        project_id: Optional[str],
        project_name: Optional[str],
        base_folder: str,
        agent_folder: str,
    ) -> str:
        parts = [p for p in (base_folder, agent_folder, (subfolder or "").strip("/")) if p]
        if project_id or project_name:
            proj_seg = f"{project_name or 'project'}_{project_id or ''}".strip("_")
            if proj_seg:
                parts.append(proj_seg)
        parts.append(file_name.lstrip("/"))
        return "/".join(parts)

    def save_file(
        self,
        file_name: str,
        content_bytes: bytes,
        subfolder: str = "uploads",
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> str:
        bucket, region, access_key, secret_key, base_folder, agent_folder = self._config()
        if not bucket:
            raise ValueError("AWS_S3_BUCKET_NAME (or AWS_S3_BUCKET) must be configured for CLOUD_PROVIDER=AWS.")

        key = self._build_key(file_name, subfolder, project_id, project_name, base_folder, agent_folder)

        try:
            import boto3
            s3 = boto3.client(
                "s3",
                region_name=region,
                aws_access_key_id=access_key or None,
                aws_secret_access_key=secret_key or None,
            )
            s3.put_object(Bucket=bucket, Key=key, Body=content_bytes)
            return f"s3://{bucket}/{key}"
        except ImportError:
            if not access_key or not secret_key:
                raise ValueError("AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are required when boto3 is not installed.")
            host = f"{bucket}.s3.{region}.amazonaws.com"
            canonical_uri = "/" + quote(key, safe="/")
            headers = sign_aws_v4_headers(
                method="PUT",
                host=host,
                canonical_uri=canonical_uri,
                canonical_querystring="",
                payload=content_bytes,
                service="s3",
                region=region,
                access_key=access_key,
                secret_key=secret_key,
            )
            resp = requests.put(f"https://{host}{canonical_uri}", headers=headers, data=content_bytes, timeout=60)
            resp.raise_for_status()
            return f"s3://{bucket}/{key}"

    def read_file(self, location: str) -> Optional[bytes]:
        if not location.startswith("s3://"):
            return None
        _, _, rest = location.partition("s3://")
        bucket, _, key = rest.partition("/")
        _, region, access_key, secret_key, _, _ = self._config()
        try:
            import boto3
            s3 = boto3.client(
                "s3",
                region_name=region,
                aws_access_key_id=access_key or None,
                aws_secret_access_key=secret_key or None,
            )
            obj = s3.get_object(Bucket=bucket, Key=key)
            return obj["Body"].read()
        except ImportError:
            if not access_key or not secret_key:
                return None
            host = f"{bucket}.s3.{region}.amazonaws.com"
            canonical_uri = "/" + quote(key, safe="/")
            headers = sign_aws_v4_headers(
                method="GET",
                host=host,
                canonical_uri=canonical_uri,
                canonical_querystring="",
                payload=b"",
                service="s3",
                region=region,
                access_key=access_key,
                secret_key=secret_key,
                content_type="",
            )
            resp = requests.get(f"https://{host}{canonical_uri}", headers=headers, timeout=60)
            if resp.status_code == 200:
                return resp.content
            return None
