"""RAG support: the embedding-model seam and the embedding-dimension safety net."""
from .embedding import (
    EmbeddingDimMismatch,
    assert_embedding_dim,
    check_embedding_dim,
    collection_dim,
    configured_dim,
    make_embedder,
)

__all__ = [
    "make_embedder",
    "assert_embedding_dim",
    "check_embedding_dim",
    "configured_dim",
    "collection_dim",
    "EmbeddingDimMismatch",
]
