# hybrid-automation-rag-engine

A production-oriented backend automation & RAG service demonstrating **deterministic-first engineering**: classical Python handles validation, regex, math, and caching at `$0` and `<1ms`, while LLMs and Qdrant vector search are invoked only when tasks require unstructured language understanding.

## Architecture

```
Caller (C# / .NET / Angular / Webhook)
   │
   ▼
FastAPI Service (app/main.py)
   ├──▶ Redis Cache & Queue (app/cache_queue.py)   ──▶ Instant hit ($0)
   ├──▶ Deterministic Router (app/router.py)       ──▶ Regex / Rules / Math ($0)
   ├──▶ Qdrant Vector RAG (app/rag_qdrant.py)      ──▶ Chunking + Dept ACL Filter
   └──▶ LLM Edge (OpenAI / Anthropic / Ollama)     ──▶ Unstructured tasks only
```

## Quick Start (Docker Compose)

```bash
docker compose up --build
# API docs available at http://localhost:8000/docs
```

## Run Tests Locally

```bash
pip install -r requirements.txt
pytest -v
```
