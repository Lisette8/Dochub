"""Embed and index document chunks in a hosted Qdrant instance."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from functools import lru_cache
import ipaddress
import logging
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import environ
from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from .chunker import chunk_text
from .extractor import SUPPORTED_EXTENSIONS, extract_directory


logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
environ.Env.read_env(PROJECT_ROOT / ".env")
DEFAULT_DOCUMENTS_DIR = "./data/documents"
DEFAULT_EMBEDDING_MODEL = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
DEFAULT_SPARSE_EMBEDDING_MODEL = "Qdrant/bm25"
DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"
DEFAULT_COLLECTION_NAME = "dochub_documents_hybrid"
RRF_K = 60
PAYLOAD_INDEXES = {
    "document_id": models.PayloadSchemaType.INTEGER,
    "chunk_index": models.PayloadSchemaType.INTEGER,
    "type_document": models.PayloadSchemaType.KEYWORD,
    "thematique": models.PayloadSchemaType.KEYWORD,
}


class CollectionSchemaMismatch(ValueError):
    """Raised when a collection does not use DocHub's hybrid vector schema."""


class CollectionDimensionMismatch(CollectionSchemaMismatch):
    """Raised when an existing dense vector has the wrong dimension."""


def _vector_sizes(vectors: Any) -> list[int]:
    if isinstance(vectors, models.VectorParams):
        return [vectors.size]
    if isinstance(vectors, dict):
        return [config.size for config in vectors.values()]
    return []


def _vector_configs(vectors: Any) -> Mapping[str | None, Any]:
    if isinstance(vectors, models.VectorParams):
        return {None: vectors}
    if isinstance(vectors, Mapping):
        return vectors
    return {}


def _sparse_vector_configs(vectors: Any) -> Mapping[str, Any]:
    return vectors if isinstance(vectors, Mapping) else {}


def _modifier_value(params: Any) -> Any:
    modifier = getattr(params, "modifier", None)
    return getattr(modifier, "value", modifier)


def _is_collection_exists_error(exc: Exception) -> bool:
    if isinstance(exc, UnexpectedResponse) and exc.status_code == 409:
        message = exc.content.decode("utf-8", errors="replace").lower()
    else:
        message = str(exc).lower()
    return any(
        phrase in message
        for phrase in ("already exists", "exists already", "existe déjà", "existe deja")
    )


def _payload_index_type(index_info: Any) -> Any:
    data_type = getattr(index_info, "data_type", None)
    return getattr(data_type, "value", data_type)


def _collection_payload_schema(collection_info: Any) -> Mapping[str, Any]:
    schema = getattr(collection_info, "payload_schema", None)
    return schema if isinstance(schema, Mapping) else {}


def _ensure_payload_indexes(
    client: QdrantClient,
    collection_name: str,
    collection_info: Any | None = None,
) -> None:
    payload_schema = (
        _collection_payload_schema(collection_info)
        if collection_info is not None
        else {}
    )
    for field_name, field_schema in PAYLOAD_INDEXES.items():
        existing_index = payload_schema.get(field_name)
        if existing_index is not None:
            existing_type = _payload_index_type(existing_index)
            if existing_type is not None and existing_type != field_schema.value:
                logger.error(
                    "Qdrant payload index for field %s has an incompatible type",
                    field_name,
                )
            continue

        try:
            client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=field_schema,
            )
        except Exception as exc:
            try:
                refreshed_schema = _collection_payload_schema(
                    client.get_collection(collection_name=collection_name)
                )
            except Exception:
                refreshed_schema = {}
            concurrent_index = refreshed_schema.get(field_name)
            if (
                concurrent_index is not None
                and _payload_index_type(concurrent_index) == field_schema.value
            ):
                continue
            logger.error(
                "Could not create Qdrant payload index for field %s (%s)",
                field_name,
                type(exc).__name__,
            )


def ensure_qdrant_collection(
    client: QdrantClient,
    collection_name: str,
    model_name: str,
) -> int:
    """Ensure the configured collection uses the expected dense+sparse schema."""
    vector_size = client.get_embedding_size(model_name)

    def validate_existing_collection() -> Any:
        info = client.get_collection(collection_name=collection_name)
        params = info.config.params
        vectors = _vector_configs(params.vectors)
        sparse_vectors = _sparse_vector_configs(
            getattr(params, "sparse_vectors", None)
        )
        dense = vectors.get(DENSE_VECTOR_NAME)
        sparse = sparse_vectors.get(SPARSE_VECTOR_NAME)
        if dense is not None and dense.size != vector_size:
            message = (
                f"La collection Qdrant « {collection_name} » utilise la dimension "
                f"{dense.size}, mais le modèle « {model_name} » produit des vecteurs "
                f"de dimension {vector_size}. La collection n’a pas été modifiée. "
                "Configurez QDRANT_COLLECTION avec le nom d’une nouvelle collection "
                "hybride."
            )
            logger.error(message)
            raise CollectionDimensionMismatch(message)
        if (
            set(vectors) != {DENSE_VECTOR_NAME}
            or dense is None
            or dense.distance != models.Distance.COSINE
            or set(sparse_vectors) != {SPARSE_VECTOR_NAME}
            or sparse is None
            or _modifier_value(sparse) != models.Modifier.IDF.value
        ):
            actual_sizes = _vector_sizes(params.vectors)
            actual_display = ", ".join(str(size) for size in actual_sizes) or "inconnue"
            message = (
                f"La collection Qdrant « {collection_name} » n’utilise pas le schéma "
                f"hybride DocHub requis (dense nommé « {DENSE_VECTOR_NAME} », "
                f"{vector_size} dimensions, cosine; sparse nommé « {SPARSE_VECTOR_NAME} », "
                f"BM25 avec IDF). Sa dimension dense actuelle est {actual_display}. "
                "La collection n’a pas été modifiée. Configurez QDRANT_COLLECTION "
                "avec le nom d’une nouvelle collection hybride."
            )
            logger.error(message)
            raise CollectionSchemaMismatch(message)
        return info

    if client.collection_exists(collection_name=collection_name):
        info = validate_existing_collection()
        _ensure_payload_indexes(client, collection_name, info)
        logger.info("Using existing Qdrant collection %s", collection_name)
        return vector_size

    try:
        client.create_collection(
            collection_name=collection_name,
            vectors_config={
                DENSE_VECTOR_NAME: models.VectorParams(
                    size=vector_size,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: models.SparseVectorParams(
                    modifier=models.Modifier.IDF,
                )
            },
        )
    except Exception as exc:
        if not _is_collection_exists_error(exc):
            raise
        logger.info(
            "Qdrant collection %s was created concurrently",
            collection_name,
        )
        info = validate_existing_collection()
        _ensure_payload_indexes(client, collection_name, info)
        return vector_size

    logger.info(
        "Created Qdrant collection %s with %s-dimensional vectors",
        collection_name,
        vector_size,
    )
    _ensure_payload_indexes(client, collection_name)
    return vector_size


def _positive_int(value: str, setting: str) -> int:
    """Parse a positive integer environment setting."""
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{setting} must be an integer") from exc
    if parsed <= 0:
        raise ValueError(f"{setting} must be greater than zero")
    return parsed


def get_chunk_settings() -> tuple[int, int]:
    """Return validated chunk size and overlap from the environment."""
    chunk_size = _positive_int(os.getenv("RAG_CHUNK_SIZE", "400"), "RAG_CHUNK_SIZE")
    try:
        chunk_overlap = int(os.getenv("RAG_CHUNK_OVERLAP", "80"))
    except ValueError as exc:
        raise ValueError("RAG_CHUNK_OVERLAP must be an integer") from exc
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("RAG_CHUNK_OVERLAP must be between zero and RAG_CHUNK_SIZE - 1")
    return chunk_size, chunk_overlap


def create_qdrant_client(
    url: str | None = None,
    api_key: str | None = None,
) -> QdrantClient:
    """Create a client for the configured hosted Qdrant instance."""
    configured_url = (url or os.getenv("QDRANT_URL", "")).strip()
    parsed_url = urlparse(configured_url)
    hostname = parsed_url.hostname
    is_loopback = hostname is not None and hostname.lower() == "localhost"
    if hostname:
        try:
            is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            pass
    if parsed_url.scheme != "https" or not hostname or is_loopback:
        raise ValueError(
            "QDRANT_URL must be an HTTPS endpoint for your hosted Qdrant instance."
        )

    configured_api_key = (
        api_key if api_key is not None else os.getenv("QDRANT_API_KEY") or None
    )
    if not configured_api_key:
        raise ValueError("QDRANT_API_KEY is required for the hosted Qdrant instance.")
    return QdrantClient(url=configured_url, api_key=configured_api_key)


@lru_cache(maxsize=4)
def _cached_embedding_model(model_name: str) -> TextEmbedding:
    return TextEmbedding(model_name=model_name)


def get_embedding_model(model_name: str | None = None) -> TextEmbedding:
    """Return a cached FastEmbed model for the configured model name."""
    configured_model = model_name or os.getenv(
        "RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL
    )
    return _cached_embedding_model(configured_model)


@lru_cache(maxsize=1)
def get_sparse_embedding_model() -> SparseTextEmbedding:
    """Return the cached French BM25 sparse embedding model."""
    return SparseTextEmbedding(
        model_name=DEFAULT_SPARSE_EMBEDDING_MODEL,
        language="french",
    )


def _embedding_text(chunk: dict[str, Any]) -> str:
    """Prefix section context for vectors without changing the displayed payload."""
    text = str(chunk["text"])
    metadata = chunk["metadata"]
    section = metadata.get("section")
    if not isinstance(section, str) or not section.strip():
        return text

    section = section.strip()
    if text.startswith(section):
        return text

    title = metadata.get("title")
    if isinstance(title, str) and title:
        title_prefix = f"{title}\n\n"
        if text.startswith(title_prefix):
            remainder = text[len(title_prefix):]
            if remainder.startswith(section):
                return text
            return f"{title_prefix}{section}\n\n{remainder}"
    return f"{section}\n\n{text}"


# Seconds. Sending vectors is slow; searches keep the client's short default.
QDRANT_WRITE_TIMEOUT = 60


class QdrantIndexer:
    """Create embeddings locally and store searchable chunks in Qdrant."""

    def __init__(
        self,
        *,
        url: str | None = None,
        api_key: str | None = None,
        collection_name: str | None = None,
        model_name: str | None = None,
        batch_size: int | None = None,
        retries: int = 3,
    ) -> None:
        """Create a Qdrant client and load the configured FastEmbed model."""
        self.url = (url or os.getenv("QDRANT_URL", "")).strip()
        self.api_key = api_key if api_key is not None else os.getenv("QDRANT_API_KEY") or None
        self.collection_name = collection_name or os.getenv(
            "QDRANT_COLLECTION", DEFAULT_COLLECTION_NAME
        )
        self.model_name = model_name or os.getenv(
            "RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL
        )
        configured_batch_size = (
            batch_size
            if batch_size is not None
            else _positive_int(os.getenv("RAG_BATCH_SIZE", "64"), "RAG_BATCH_SIZE")
        )
        self.batch_size = _positive_int(str(configured_batch_size), "RAG_BATCH_SIZE")
        self.retries = _positive_int(str(retries), "retries")
        self.client = create_qdrant_client(self.url, self.api_key)
        self.embedding_model = get_embedding_model(self.model_name)
        self.sparse_embedding_model = get_sparse_embedding_model()

    def ensure_collection(self) -> None:
        """Create the configured collection with the model's vector dimensions."""
        ensure_qdrant_collection(
            self.client,
            self.collection_name,
            self.model_name,
        )

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed text in batches, retrying failed batches with exponential backoff."""
        embeddings: list[list[float]] = []
        for batch_start in range(0, len(texts), self.batch_size):
            batch = texts[batch_start : batch_start + self.batch_size]
            for attempt in range(self.retries):
                try:
                    batch_embeddings = list(self.embedding_model.embed(batch))
                    embeddings.extend(
                        [float(value) for value in embedding]
                        for embedding in batch_embeddings
                    )
                    break
                except Exception as exc:
                    if attempt + 1 == self.retries:
                        logger.exception(
                            "Embedding batch failed after %s attempts", self.retries
                        )
                        raise
                    delay = 2**attempt
                    logger.warning(
                        "Embedding batch failed (attempt %s/%s); retrying in %s seconds: %s",
                        attempt + 1,
                        self.retries,
                        delay,
                        exc,
                    )
                    time.sleep(delay)
        return embeddings

    def embed_sparse_texts(self, texts: list[str]) -> list[models.SparseVector]:
        """Create French BM25 vectors for document chunks."""
        embeddings = list(self.sparse_embedding_model.embed(texts))
        return [
            models.SparseVector(
                indices=[int(value) for value in embedding.indices],
                values=[float(value) for value in embedding.values],
            )
            for embedding in embeddings
        ]

    def embed_sparse_query(self, query: str) -> models.SparseVector:
        """Create a French BM25 query vector using FastEmbed's query tokenizer."""
        embeddings = list(self.sparse_embedding_model.query_embed(query))
        if not embeddings:
            raise ValueError("Le modèle BM25 n’a renvoyé aucun embedding.")
        embedding = embeddings[0]
        return models.SparseVector(
            indices=[int(value) for value in embedding.indices],
            values=[float(value) for value in embedding.values],
        )

    def upsert_chunks(self, chunks: list[dict[str, Any]]) -> int:
        """Embed and upsert chunks, returning the number of indexed points."""
        if not chunks:
            return 0
        self.ensure_collection()
        indexed = 0
        for batch_start in range(0, len(chunks), self.batch_size):
            batch = chunks[batch_start : batch_start + self.batch_size]
            embedding_texts = [_embedding_text(chunk) for chunk in batch]
            vectors = self.embed_texts(embedding_texts)
            sparse_vectors = self.embed_sparse_texts(embedding_texts)
            points = [
                models.PointStruct(
                    id=chunk["id"],
                    vector={
                        DENSE_VECTOR_NAME: vector,
                        SPARSE_VECTOR_NAME: sparse_vector,
                    },
                    payload={"text": chunk["text"], **chunk["metadata"]},
                )
                for chunk, vector, sparse_vector in zip(
                    batch, vectors, sparse_vectors, strict=True
                )
            ]
            self.client.upsert(
                collection_name=self.collection_name,
                points=points,
                wait=True,
                timeout=QDRANT_WRITE_TIMEOUT,
            )
            indexed += len(points)
        return indexed

    def replace_document_chunks(
        self,
        document_id: int,
        chunks: list[dict[str, Any]],
    ) -> int:
        """Upsert current document chunks and remove stale chunks from earlier versions."""
        if not chunks:
            self.delete_document(document_id)
            return 0

        indexed = self.upsert_chunks(chunks)
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_id",
                            match=models.MatchValue(value=document_id),
                        ),
                        models.FieldCondition(
                            key="chunk_index",
                            range=models.Range(gte=len(chunks)),
                        ),
                    ]
                )
            ),
            wait=True,
            timeout=QDRANT_WRITE_TIMEOUT,
        )
        return indexed

    def delete_document(self, document_id: int) -> None:
        """Delete every indexed chunk belonging to a document."""
        if not self.client.collection_exists(collection_name=self.collection_name):
            return
        self.ensure_collection()
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_id",
                            match=models.MatchValue(value=document_id),
                        )
                    ]
                )
            ),
            wait=True,
            timeout=QDRANT_WRITE_TIMEOUT,
        )

    def search(
        self,
        query: str,
        top_k: int = 5,
        filter: models.Filter | None = None,
    ) -> list[dict[str, Any]]:
        """Return the closest matching chunks with scores and their payloads."""
        if top_k <= 0:
            raise ValueError("top_k must be greater than zero")
        self.ensure_collection()
        dense_vector = self.embed_texts([query])[0]
        sparse_vector = self.embed_sparse_query(query)
        dense_response = self.client.query_points(
            collection_name=self.collection_name,
            query=dense_vector,
            using=DENSE_VECTOR_NAME,
            query_filter=filter,
            limit=top_k,
            with_payload=True,
        )
        sparse_response = self.client.query_points(
            collection_name=self.collection_name,
            query=sparse_vector,
            using=SPARSE_VECTOR_NAME,
            query_filter=filter,
            limit=top_k,
            with_payload=True,
        )
        ranked: dict[Any, dict[str, Any]] = {}
        for rank, point in enumerate(dense_response.points, start=1):
            ranked[point.id] = {
                "id": point.id,
                "score": float(point.score),
                "dense_score": float(point.score),
                "sparse_score": None,
                "rrf_score": 1 / (RRF_K + rank),
                "payload": point.payload or {},
            }
        for rank, point in enumerate(sparse_response.points, start=1):
            result = ranked.setdefault(
                point.id,
                {
                    "id": point.id,
                    "score": 0.0,
                    "dense_score": None,
                    "sparse_score": None,
                    "rrf_score": 0.0,
                    "payload": point.payload or {},
                },
            )
            result["sparse_score"] = float(point.score)
            result["rrf_score"] += 1 / (RRF_K + rank)

        return sorted(
            ranked.values(),
            key=lambda result: result["rrf_score"],
            reverse=True,
        )[:top_k]


def run_ingestion(directory: str | Path | None = None) -> dict[str, int]:
    """Extract, chunk, and index all supported files in a directory."""
    root = Path(directory or os.getenv("RAG_DOCUMENTS_DIR", DEFAULT_DOCUMENTS_DIR))
    if not root.is_dir():
        raise NotADirectoryError(f"Documents directory does not exist: {root}")

    chunk_size, chunk_overlap = get_chunk_settings()

    paths = [path for path in root.rglob("*") if path.is_file()]
    supported_count = sum(path.suffix.lower() in SUPPORTED_EXTENSIONS for path in paths)
    unsupported_count = len(paths) - supported_count
    indexer = QdrantIndexer()
    indexer.ensure_collection()

    extracted_count = 0
    files_processed = 0
    chunks_created = 0
    failures = 0
    for document in extract_directory(root):
        extracted_count += 1
        metadata = document["metadata"]
        source = str(metadata.get("source_path") or metadata.get("source") or "unknown")
        try:
            chunks = chunk_text(
                str(document["text"]),
                metadata,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            chunks_created += len(chunks)
            indexed = indexer.upsert_chunks(chunks)
            files_processed += 1
            logger.info("Indexed %s (%s chunks)", source, indexed)
        except Exception:
            failures += 1
            logger.exception("Failed to process document %s", source)

    failures += supported_count - extracted_count
    summary = {
        "files_processed": files_processed,
        "chunks_created": chunks_created,
        "failures": failures,
        "unsupported_files": unsupported_count,
    }
    logger.info(
        "Ingestion complete: %s files processed, %s chunks created, %s failures, "
        "%s unsupported files",
        summary["files_processed"],
        summary["chunks_created"],
        summary["failures"],
        summary["unsupported_files"],
    )
    return summary


def main() -> None:
    """Run document ingestion from the command line."""
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Index documents in Qdrant.")
    parser.add_argument(
        "directory",
        nargs="?",
        default=os.getenv("RAG_DOCUMENTS_DIR", DEFAULT_DOCUMENTS_DIR),
        help="directory containing documents to index",
    )
    arguments = parser.parse_args()
    run_ingestion(arguments.directory)


if __name__ == "__main__":
    main()
