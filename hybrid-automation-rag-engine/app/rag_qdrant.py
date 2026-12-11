import os
import uuid
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)
from app.auth import Principal

COLLECTION = "company_docs"


def get_qdrant() -> QdrantClient:
    api_key = os.getenv("QDRANT_API_KEY")
    if not api_key:
        raise RuntimeError("QDRANT_API_KEY is required")
    return QdrantClient(
        url=os.getenv("QDRANT_URL", "http://qdrant:6333"),
        api_key=api_key,
    )


def ensure_collection(client: QdrantClient, vector_size: int = 1536) -> None:
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
        )


def chunk_text(text: str, size: int = 400, overlap: int = 60) -> list[str]:
    words = text.split()
    step = max(1, size - overlap)
    return [" ".join(words[i : i + size]) for i in range(0, len(words), step)]


def upsert_chunks(
    client: QdrantClient,
    chunks: list[str],
    vectors: list[list[float]],
    principal: Principal,
) -> int:
    if len(chunks) != len(vectors):
        raise ValueError("Each chunk must have exactly one vector")
    points = [
        PointStruct(
            id=str(uuid.uuid4()),
            vector=vec,
            payload={
                "text": chunk,
                "tenant_id": principal.tenant_id,
                "dept": principal.department,
            },
        )
        for chunk, vec in zip(chunks, vectors)
    ]
    client.upsert(collection_name=COLLECTION, points=points)
    return len(points)


def search_docs(
    client: QdrantClient,
    query_vec: list[float],
    principal: Principal,
    limit: int = 5,
):
    if not 1 <= limit <= 20:
        raise ValueError("Search limit must be between 1 and 20")
    acl_filter = Filter(
        must=[
            FieldCondition(
                key="tenant_id", match=MatchValue(value=principal.tenant_id)
            ),
            FieldCondition(
                key="dept", match=MatchValue(value=principal.department)
            ),
        ]
    )
    return client.query_points(
        collection_name=COLLECTION,
        query=query_vec,
        query_filter=acl_filter,
        limit=limit,
    )
