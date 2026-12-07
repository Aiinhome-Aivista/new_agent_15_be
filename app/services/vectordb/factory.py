"""Factory routing VECTOR_DB_PROVIDER (DEFAULT | CHROMA | AWS | AZURE)."""
from typing import Optional
from app.services.storage.base import cfg_val
from app.services.vectordb.base import BaseVectorDBProvider
from app.services.vectordb.local_chroma_provider import LocalChromaProvider
from app.services.vectordb.aws_vector_provider import AWSVectorProvider
from app.services.vectordb.azure_vector_provider import AzureVectorProvider


class VectorDBFactory:
    @staticmethod
    def get_provider(
        provider_override: Optional[str] = None,
        persist_dir: Optional[str] = None,
    ) -> BaseVectorDBProvider:
        if persist_dir:
            return LocalChromaProvider(persist_dir=persist_dir)

        provider = str(provider_override or cfg_val("VECTOR_DB_PROVIDER", "DEFAULT") or "DEFAULT").strip().upper()
        if provider == "AWS":
            return AWSVectorProvider()
        if provider == "AZURE":
            return AzureVectorProvider()
        return LocalChromaProvider()
