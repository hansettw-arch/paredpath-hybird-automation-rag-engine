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

COLLECTION = "company_docs"


def get_qdrant() -> QdrantClient:
    return QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"))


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
    client: QdrantClient, chunks: list[str], vectors: list[list[float]], dept: str
) -> int:
    points = [
        PointStruct(
            id=str(uuid.uuid4()),
            vector=vec,
            payload={"text": chunk, "dept": dept},
        )
        for chunk, vec in zip(chunks, vectors)
    ]
    client.upsert(collection_name=COLLECTION, points=points)
    return len(points)


def search_docs(client: QdrantClient, query_vec: list[float], dept: str, limit: int = 5):
    acl_filter = Filter(
        must=[FieldCondition(key="dept", match=MatchValue(value=dept))]
    )
    return client.query_points(
        collection_name=COLLECTION,
        query=query_vec,
        query_filter=acl_filter,
        limit=limit,
    )
