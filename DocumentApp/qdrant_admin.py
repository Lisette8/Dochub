import os
import re
from typing import Any

from qdrant_client import QdrantClient, models

from rag.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    QdrantIndexer,
    create_qdrant_client,
    ensure_qdrant_collection,
    get_embedding_model,
)


COLLECTION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SCROLL_BATCH_SIZE = 256


def _client() -> QdrantClient:
    return create_qdrant_client()


def _validate_collection_name(name: str) -> None:
    if not COLLECTION_NAME_PATTERN.fullmatch(name):
        raise ValueError("Nom de collection invalide.")


def _vector_configs(vectors: Any) -> dict[str | None, models.VectorParams]:
    if isinstance(vectors, models.VectorParams):
        return {None: vectors}
    if isinstance(vectors, dict):
        return vectors
    return {}


def _vector_dimensions(vectors: Any) -> int | dict[str, int] | None:
    configs = _vector_configs(vectors)
    if not configs:
        return None
    if None in configs:
        return configs[None].size
    return {name: config.size for name, config in configs.items() if name is not None}


def _vector_distances(vectors: Any) -> str | dict[str, str] | None:
    configs = _vector_configs(vectors)
    if not configs:
        return None
    if None in configs:
        return configs[None].distance.value
    return {
        name: config.distance.value
        for name, config in configs.items()
        if name is not None
    }


def _status_value(status: Any) -> str:
    return getattr(status, "value", str(status))


def _collection_summary(name: str, info: Any) -> dict[str, Any]:
    vectors = info.config.params.vectors
    return {
        "name": name,
        "points_count": info.points_count or 0,
        "dimension": _vector_dimensions(vectors),
        "distance": _vector_distances(vectors),
        "status": _status_value(info.status),
        "vector_names": [
            vector_name
            for vector_name in _vector_configs(vectors)
            if vector_name is not None
        ],
    }


def list_collections() -> list[dict[str, Any]]:
    client = _client()
    return [
        _collection_summary(
            collection.name,
            client.get_collection(collection_name=collection.name),
        )
        for collection in client.get_collections().collections
    ]


def collection_details(name: str) -> dict[str, Any]:
    _validate_collection_name(name)
    info = _client().get_collection(collection_name=name)
    details = _collection_summary(name, info)
    details["vectors_config"] = info.config.params.vectors
    details["sparse_vectors_config"] = info.config.params.sparse_vectors
    return details


def ensure_active_collection() -> dict[str, Any]:
    name = active_collection_name()
    model_name = os.getenv("RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
    client = _client()
    expected_dimension = ensure_qdrant_collection(client, name, model_name)
    info = client.get_collection(collection_name=name)
    return {
        **_collection_summary(name, info),
        "expected_dimension": expected_dimension,
    }


def _point_data(point: Any) -> dict[str, Any]:
    return {"id": point.id, "payload": point.payload or {}}


def sample_points(name: str, limit: int, offset: int) -> dict[str, Any]:
    _validate_collection_name(name)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("La limite doit être positive.")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("L’offset ne peut pas être négatif.")

    client = _client()
    cursor: int | str | None = None
    remaining = offset
    while remaining:
        batch, cursor = client.scroll(
            collection_name=name,
            limit=min(remaining, SCROLL_BATCH_SIZE),
            offset=cursor,
            with_payload=True,
            with_vectors=False,
        )
        if not batch:
            return {"points": [], "offset": offset, "next_offset": None}
        remaining -= len(batch)

    records: list[Any] = []
    while len(records) <= limit:
        batch, cursor = client.scroll(
            collection_name=name,
            limit=min(limit + 1 - len(records), SCROLL_BATCH_SIZE),
            offset=cursor,
            with_payload=True,
            with_vectors=False,
        )
        records.extend(batch)
        if not batch or cursor is None:
            break

    has_more = len(records) > limit
    points = [_point_data(point) for point in records[:limit]]
    return {
        "points": points,
        "offset": offset,
        "next_offset": offset + limit if has_more else None,
    }


def indexed_document_ids(name: str) -> set[Any]:
    _validate_collection_name(name)
    client = _client()
    document_ids: set[Any] = set()
    cursor: int | str | None = None
    while True:
        points, cursor = client.scroll(
            collection_name=name,
            limit=SCROLL_BATCH_SIZE,
            offset=cursor,
            with_payload=["document_id"],
            with_vectors=False,
        )
        document_ids.update(
            point.payload["document_id"]
            for point in points
            if point.payload and "document_id" in point.payload
        )
        if cursor is None:
            return document_ids


def document_chunks(document_id: int) -> list[dict[str, Any]]:
    """Return indexed chunk payloads for one document in the active collection."""
    name = active_collection_name()
    _validate_collection_name(name)
    client = _client()
    query_filter = models.Filter(
        must=[
            models.FieldCondition(
                key="document_id",
                match=models.MatchValue(value=document_id),
            )
        ]
    )
    chunks: list[dict[str, Any]] = []
    cursor: int | str | None = None
    while True:
        points, cursor = client.scroll(
            collection_name=name,
            scroll_filter=query_filter,
            limit=SCROLL_BATCH_SIZE,
            offset=cursor,
            with_payload=["document_id", "chunk_index", "section", "page", "text"],
            with_vectors=False,
        )
        chunks.extend(point.payload or {} for point in points)
        if cursor is None:
            return chunks


def search(
    name: str,
    query: str,
    top_k: int,
    query_filter: models.Filter | None = None,
) -> list[dict[str, Any]]:
    _validate_collection_name(name)
    if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0:
        raise ValueError("Le nombre de résultats doit être positif.")

    client = _client()
    if name == active_collection_name():
        model_name = os.getenv("RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
        ensure_qdrant_collection(client, name, model_name)
    collection = client.get_collection(collection_name=name)
    vectors = _vector_configs(collection.config.params.vectors)
    embedding_model = get_embedding_model()
    embeddings = list(embedding_model.embed([query]))
    if not embeddings:
        raise ValueError("Le modèle n’a renvoyé aucun embedding.")
    embedding = [float(value) for value in embeddings[0]]
    matching_vectors = [
        vector_name
        for vector_name, vector_config in vectors.items()
        if vector_config.size == len(embedding)
    ]
    if vectors and not matching_vectors:
        raise ValueError(
            "Aucun vecteur de cette collection ne correspond à la dimension du modèle."
        )
    vector_name = matching_vectors[0] if matching_vectors else None

    response = client.query_points(
        collection_name=name,
        query=embedding,
        using=vector_name,
        limit=top_k,
        query_filter=query_filter,
        with_payload=True,
        with_vectors=False,
    )
    return [
        {
            "id": point.id,
            "score": point.score,
            "payload": point.payload or {},
        }
        for point in response.points
    ]


def hybrid_search(
    name: str,
    query: str,
    top_k: int,
    query_filter: models.Filter | None = None,
) -> list[dict[str, Any]]:
    """Search the active hybrid collection and fuse dense/sparse ranks with RRF."""
    if name != active_collection_name():
        raise ValueError("La recherche hybride exige la collection RAG active.")
    return QdrantIndexer(collection_name=name).search(
        query,
        top_k=top_k,
        filter=query_filter,
    )


def active_collection_name() -> str:
    return os.getenv("QDRANT_COLLECTION", "dochub_documents_hybrid")
