"""Factory routing CLOUD_PROVIDER (DEFAULT | LOCAL | AWS | AZURE)."""
from app.services.storage.base import BaseStorageProvider, cfg_val
from app.services.storage.local_storage import LocalStorageProvider
from app.services.storage.aws_storage import AWSStorageProvider
from app.services.storage.azure_storage import AzureStorageProvider


class StorageFactory:
    @staticmethod
    def get_provider(provider_override: str | None = None) -> BaseStorageProvider:
        provider = str(provider_override or cfg_val("CLOUD_PROVIDER", "DEFAULT") or "DEFAULT").strip().upper()
        if provider == "AWS":
            return AWSStorageProvider()
        if provider == "AZURE":
            return AzureStorageProvider()
        return LocalStorageProvider()
