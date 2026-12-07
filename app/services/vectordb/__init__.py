"""Dynamic Vector DB / Chroma provider package (Strategy & Factory)."""
from app.services.vectordb.base import BaseVectorDBProvider
from app.services.vectordb.local_chroma_provider import LocalChromaProvider, resolve_local_chroma_dir
from app.services.vectordb.aws_vector_provider import AWSVectorProvider, OpenSearchVectorClient, OpenSearchVectorCollection
from app.services.vectordb.azure_vector_provider import AzureVectorProvider, AzureSearchVectorClient, AzureSearchVectorCollection
from app.services.vectordb.factory import VectorDBFactory

__all__ = [
    "BaseVectorDBProvider",
    "LocalChromaProvider",
    "AWSVectorProvider",
    "AzureVectorProvider",
    "VectorDBFactory",
    "OpenSearchVectorClient",
    "OpenSearchVectorCollection",
    "AzureSearchVectorClient",
    "AzureSearchVectorCollection",
    "resolve_local_chroma_dir",
]
