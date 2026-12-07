"""Dynamic Storage provider package (Strategy & Factory)."""
from app.services.storage.base import BaseStorageProvider
from app.services.storage.local_storage import LocalStorageProvider
from app.services.storage.aws_storage import AWSStorageProvider
from app.services.storage.azure_storage import AzureStorageProvider
from app.services.storage.factory import StorageFactory

__all__ = [
    "BaseStorageProvider",
    "LocalStorageProvider",
    "AWSStorageProvider",
    "AzureStorageProvider",
    "StorageFactory",
]
