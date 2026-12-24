# DocHub RAG Setup Guide

Developer handoff for configuring, running, and maintaining DocHub's retrieval-augmented document search.

## 1. What the RAG module does

DocHub extracts text from uploaded documents, splits it into overlapping passages, creates embeddings locally with FastEmbed, and stores the passages and vectors in a hosted Qdrant collection. When an authenticated user asks a question in the assistant, DocHub embeds the query, retrieves relevant passages, and returns document links and excerpts.

The current assistant is retrieval-based: it shows retrieved evidence and excerpts; it does not call a generative language model to write a new answer.

### Request and indexing lifecycle

1. A user with document-management access uploads or replaces a document in the DocHub document area.
2. Django saves the document. A `post_save` signal waits until the database transaction commits, then extracts and indexes the file.
3. Supported files are parsed, chunked, embedded, and upserted into the configured Qdrant collection.
4. When a document is deleted, its chunks are removed from Qdrant after the database transaction commits.
5. The assistant embeds a question, searches Qdrant, applies score and identifier ranking, and links results back to current DocHub documents.

Relevant implementation: `DocumentApp/rag.py`, `DocumentApp/signals.py`, `DocumentApp/rag_search.py`, `DocumentApp/assistant_views.py`, and `rag/`.

## 2. Prerequisites

- Git
- Docker Desktop with Docker Compose
- Access to a Qdrant Cloud cluster, including its HTTPS endpoint and API key
- Network access from the Django container to Qdrant Cloud and, on first model use, to download the embedding model

The repository's Dockerfile uses Python 3.12. The default database stack uses Oracle Free in Docker.

## 3. Configure the environment

From the repository root, copy the example file and edit the new `.env` file:

**Windows PowerShell**

```powershell
Copy-Item .env.example .env
```

**macOS / Linux**

```bash
cp .env.example .env
```

Fill in the required values. Do not commit `.env`; it contains credentials and is excluded by `.gitignore`.

### Required values

| Variable | What to set |
|---|---|
| `SECRET_KEY` | A private Django secret. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(50))"`. |
| `DB_USER` | Oracle application user to create in the database container. |
| `DB_PASSWORD` | Password for the Oracle application user. |
| `DB_ROOT_PASSWORD` | Password for the Oracle container's administrative account. |
| `QDRANT_URL` | HTTPS endpoint copied from the Qdrant Cloud cluster dashboard. |
| `QDRANT_API_KEY` | API key for that cluster. Keep it private. |
| `QDRANT_COLLECTION` | Collection name to use, e.g. `dochub_documents` (letters, numbers, `_`, `-`; max 64 characters). |

Use the Qdrant cluster endpoint beginning with `https://`. The application requires an HTTPS hosted endpoint and an API key; a local or loopback Qdrant URL is intentionally rejected.

The example's database settings are `DB_HOST=db`, `DB_PORT=1521`, and `DB_NAME=FREEPDB1`. Keep `DB_HOST=db` when using Docker Compose so Django can reach the database service. `DEBUG=True` is for development only.

### RAG settings in `.env.example`

| Variable | Example value | Purpose |
|---|---:|---|
| `QDRANT_COLLECTION` | Set a collection name, e.g. `dochub_documents` | Active collection; created automatically when needed. |
| `RAG_EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | FastEmbed model used for both document and query embeddings. |
| `RAG_CHUNK_SIZE` | `500` | Maximum passage size used during document indexing. |
| `RAG_CHUNK_OVERLAP` | `150` | Overlap between adjacent chunks; must be less than chunk size. |
| `RAG_BATCH_SIZE` | `64` | Number of texts processed per embedding batch. |
| `RAG_SEARCH_TOP_K` | `12` | Maximum search passages considered for a normal question. |
| `RAG_MIN_SCORE` | `0.30` | Minimum cosine score retained by normal search. |
| `RAG_SCORE_HIGH` / `RAG_SCORE_MEDIUM` | `0.60` / `0.45` | Labels a result's relevance in the assistant response. |
| `RAG_ID_POOL` | `50` | Candidate count when a question includes sprint or story identifiers. |
| `RAG_ID_BOOST` / `RAG_ID_PENALTY` | `0.15` / `0.15` | Identifier-based ranking adjustments. |

The values above come from `.env.example`. The code also has fallback defaults when a setting is omitted; keep the example file as the source of the team's intended development configuration. Changing the embedding model may make an existing collection incompatible because vector dimensions must match. Use a new collection name for a model migration and reindex into it rather than changing the model against a populated collection.

## 4. Start DocHub

Run commands from the repository root:

```bash
docker compose up --build -d
docker compose ps
```

Wait until the `db` service reports `healthy` and the `web` service is running. Then initialize the database and create an administrator:

```bash
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

Open the application at <http://localhost:8000>. Docker Compose exposes the web service on port 8000 by default; set `WEB_HOST_PORT` in `.env` if that port is already in use.

The first request that uses RAG may take longer while FastEmbed downloads and initializes the configured model. Qdrant's collection is created automatically when indexing or searching, using the configured model's vector size and cosine distance.

## 5. Index documents and verify search

### Automatic indexing

Save or replace a document through DocHub's document management interface. Once the database transaction commits, the signal indexes it in Qdrant. Supported formats are:

- PDF
- DOCX
- TXT
- Markdown (`.md`, `.markdown`)
- HTML (`.html`, `.htm`)

PDF indexing requires extractable text. Image-only/scanned PDFs need OCR, which is not currently part of this pipeline. A file with no extractable text produces no searchable passages.

### Reindex existing DocHub records

Use this after configuring RAG for the first time, changing chunking settings, or recovering an index:

```bash
docker compose exec web python manage.py reindex_documents
```

The command prints a success/error summary and logs failures per document. Inspect both the command output and web logs; a completed command can still report individual failures.

To inspect matching passages and their scores while tuning search thresholds:

```bash
docker compose exec web python manage.py rag_probe "your test question"
```

Sign in to DocHub and open <http://localhost:8000/documents/assistant/> to test natural questions and explicit identifiers such as `Sprint 1` or `US-15`. Results require indexed documents that are still present in the DocHub database.

## 6. Useful development commands

```bash
# Follow Django logs
docker compose logs -f web

# Run the document/RAG app tests
docker compose exec web python manage.py test DocumentApp

# Apply migrations after pulling code
docker compose exec web python manage.py migrate

# Stop services (keeps the Oracle named volume)
docker compose down
```

Avoid `docker compose down -v` unless you intentionally want to delete the local Oracle data volume.

For local development or tests without Oracle, the project supports SQLite with `DB_ENGINE=sqlite`. The application still needs valid hosted Qdrant settings for real indexing and search.

## 7. Troubleshooting

| Symptom | Checks / action |
|---|---|
| Startup fails because a required environment value is missing | Check `.env` is in the repository root and contains database credentials and `SECRET_KEY`. Restart the stack after editing it. |
| Qdrant rejects the connection or authentication | Verify `QDRANT_URL` is the cluster's full HTTPS endpoint and `QDRANT_API_KEY` belongs to that cluster. Check outbound network access from Docker. |
| Collection/model dimension mismatch | The collection was created with vectors from another model. Keep the existing model, or configure a new collection name and reindex. Do not delete a shared collection to resolve this. |
| A document upload succeeds but no passages appear | Check `docker compose logs web`; verify the file extension is supported and the PDF contains extractable text. Run `reindex_documents` after fixing the source or configuration. |
| Assistant reports no relevant content | Confirm the document is indexed, test a query using `rag_probe`, and review `RAG_MIN_SCORE` and the relevance thresholds. |
| Port 8000 or 1521 is already occupied | Set `WEB_HOST_PORT` or `ORACLE_HOST_PORT` in `.env`, then recreate the affected service. |

## 8. Where to make changes

- **Extraction and supported formats:** `rag/extractor.py`
- **Chunking and overlap rules:** `rag/chunker.py`
- **Embedding, Qdrant connection, and indexing:** `rag/embedder.py`
- **DocHub document indexing/deletion:** `DocumentApp/rag.py` and `DocumentApp/signals.py`
- **Search ranking and response formatting:** `DocumentApp/rag_search.py`
- **Assistant request handling:** `DocumentApp/assistant_views.py`
- **Backfill and diagnostics:** `DocumentApp/management/commands/reindex_documents.py` and `rag_probe.py`
- **Configuration template:** `.env.example`

When modifying ingestion or ranking, run `docker compose exec web python manage.py test DocumentApp` and verify a real indexed document against the configured Qdrant cluster.
