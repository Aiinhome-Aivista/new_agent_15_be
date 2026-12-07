"""Factory routing DB_PROVIDER (DEFAULT | LOCAL | AWS | AZURE | SQLITE) cleanly."""
import os
from app.services.db.base import BaseDBProvider
from app.services.db.default_provider import DefaultDBProvider
from app.services.db.aws_provider import AWSDBProvider
from app.services.db.azure_provider import AzureDBProvider


class _ExplicitURLProvider(BaseDBProvider):
    def __init__(self, uri: str, provider_name: str = "EXPLICIT_URL"):
        self._uri = uri
        self.provider_name = provider_name

    def build_uri(self) -> str:
        return self._uri


class _SQLiteProvider(BaseDBProvider):
    provider_name = "SQLITE"

    def build_uri(self) -> str:
        sqlite_path = os.getenv(
            "SQLITE_DB_PATH",
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "devaa.db")),
        ).strip()
        return f"sqlite:///{sqlite_path}"


class DBFactory:
    @staticmethod
    def get_provider(provider_override: str | None = None) -> BaseDBProvider:
        explicit_url = os.getenv("DATABASE_URL", "").strip()
        if explicit_url and provider_override is None:
            return _ExplicitURLProvider(explicit_url)

        provider = (provider_override or os.getenv("DB_PROVIDER") or "DEFAULT").strip().upper()
        if provider == "AWS":
            return AWSDBProvider()
        if provider == "AZURE":
            return AzureDBProvider()
        if provider == "SQLITE":
            return _SQLiteProvider()
        return DefaultDBProvider()
