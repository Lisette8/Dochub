# DocHub RAG Setup Guide

Developer handoff for configuring, running, and maintaining DocHub's retrieval-augmented document search. For a French overview of the whole Documents module, see [MODULE_DOCUMENTS.md](MODULE_DOCUMENTS.md).

## 1. What the RAG module does

DocHub extracts text from uploaded documents, splits it into passages without crossing detected section boundaries, creates dense and sparse embeddings locally with FastEmbed, and stores the passages and vectors in a hosted Qdrant collection. Searches combine the dense multilingual model and French BM25 sparse vectors, then fuse their rankings with reciprocal rank fusion (RRF). The authenticated assistant expands its best matches with contiguous chunks from the same section family and can use an OpenAI-compatible language model to write a cited answer.

### Request and indexing lifecycle

1. A user with document-management access uploads or replaces a document in the DocHub document area.
2. Django saves the document. A `post_save` signal waits until the database transaction commits, then queues the file for extraction and indexing in a background thread (`DocumentApp/background.py`), one document at a time. The response does not wait for it.
3. Supported files are parsed, chunked, embedded, and upserted into the configured Qdrant collection.
4. When a file is added or replaced, `summarize_document` saves a short summary written by the LLM from the first 6,000 characters. A failure is logged and an administrator can retry from the document page.
5. When a document is deleted, its chunks are removed from Qdrant after the database transaction commits.
6. The assistant embeds a question, searches Qdrant, applies score, identifier, and section ranking, loads nearby chunks for its best matches, and links sources back to current DocHub documents.
7. If `DOCUMENT_LLM_API_KEY` is configured, the assistant sends the question and numbered source groups to the configured chat-completion API. Without a key or when the service is unavailable, it displays the existing retrieved excerpts instead.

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
| `QDRANT_COLLECTION` | New collection name to use, e.g. `dochub_documents_hybrid` (letters, numbers, `_`, `-`; max 64 characters). |

Use the Qdrant cluster endpoint beginning with `https://`. The application requires an HTTPS hosted endpoint and an API key; a local or loopback Qdrant URL is intentionally rejected.

The example's database settings are `DB_HOST=db`, `DB_PORT=1521`, and `DB_NAME=FREEPDB1`. Keep `DB_HOST=db` when using Docker Compose so Django can reach the database service. `DEBUG=True` is for development only.

### RAG settings in `.env.example`

| Variable | Example value | Purpose |
|---|---:|---|
| `QDRANT_COLLECTION` | `dochub_documents_hybrid` | New active hybrid collection; created automatically when needed. |
| `RAG_EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384-dimensional FastEmbed dense model for both documents and queries. |
| Sparse model | `Qdrant/bm25`, language `french` | FastEmbed lexical sparse model; Qdrant applies its IDF modifier. |
| `RAG_CHUNK_SIZE` | `400` | Maximum passage size in characters used during document indexing. |
| `RAG_CHUNK_OVERLAP` | `80` | Approximate overlap in characters between adjacent chunks; must be less than chunk size. |
| `RAG_BATCH_SIZE` | `64` | Number of texts processed per embedding batch. |
| `RAG_SEARCH_TOP_K` | `12` | Maximum search passages considered for a normal question. |
| `RAG_MIN_SCORE` | `0.30` | Minimum dense cosine score retained by normal search. Exact requested codes, section references, years, amounts, and longer numbers remain eligible below the threshold; an isolated one- or two-digit number does not. RRF is never compared to this threshold. |
| `RAG_SCORE_HIGH` / `RAG_SCORE_MEDIUM` | `0.60` / `0.45` | Labels a result's relevance in the assistant response. |
| `RAG_ID_POOL` | `50` | Candidate count when a question includes sprint or story identifiers. |
| `RAG_ID_BOOST` / `RAG_ID_PENALTY` | `0.15` / `0.15` | Identifier-based ranking adjustments. |
| `DOCUMENT_LLM_BASE_URL` | `https://api.groq.com/openai/v1` | Base URL of an OpenAI-compatible chat-completion service. |
| `DOCUMENT_LLM_API_KEY` | *(empty)* | Optional API key. Leave empty to use retrieval-only excerpt fallback. |
| `DOCUMENT_LLM_MODEL` | `qwen/qwen3.8-27b` | Chat-completion model name. |
| `DOCUMENT_LLM_TIMEOUT` | `30` | Request timeout in seconds. |
| `USER_SHOW_DOCUMENT_LIST` | `false` | Shows the document list to users below the assistant. The code defaults to `true` when the variable is absent. |

The values above come from `.env.example`. The code also has fallback defaults when a setting is omitted; keep the example file as the source of the team's intended development configuration. The hybrid schema has a named `dense` cosine vector and a named `sparse` BM25 vector with Qdrant IDF. An existing collection with the old dense-only schema is rejected without modification. Set `QDRANT_COLLECTION` to a new collection name (the example uses `dochub_documents_hybrid`) before indexing; the application does not migrate or delete an existing collection.

## 3.1 Section-aware extraction and retrieval

The chunker recognizes Markdown headings (`#` through `###`), numbered headings, and named headings such as chapters, articles, sections, parts, and annexes. For PDFs, standalone text larger than the page's typical font or set in a bold font is used as a heading signal. A label followed by content on the same line (for example, `Stories : US-14`) is not promoted to a heading just because it is bold. Parent/child headings are recorded as a path, such as `2.3 Sprint 3 > Livrables`. Repeated page headers, page numbers, table rows, and ordinary sequential numbered lists are not section boundaries. When the text is ambiguous, it is left unclassified.

When a table's rows and columns are detectable from tab or pipe delimiters, all cells in a row remain together in one chunk. In PDFs, tables drawn with borders are read cell by cell with PDFium: each row becomes one tab-separated line, a code wrapped in its cell (`US-` / `60`) is rejoined, a merged cell is repeated on each of its rows, and an empty cell is written `-`. Other PDF tables use positioned text to join wrapped cell lines into their row. Column headers are repeated in chunks that contain table rows, including detectable table continuations at the top of the next page. If the extraction does not provide enough structure to identify a table, the existing paragraph/sentence chunking is retained.

A recognized heading starts a new chunk group; overlap stays within that section. Its `section` path is stored in the point payload and remains active across following pages until another heading appears. Section context is prepended to the dense and sparse embedding input where it is not already present in the chunk. The displayed excerpt omits that duplicated heading and the assistant shows the section beside the page number.

Questions containing a reference such as `Sprint 3`, `Article 5`, `section 2.4`, `Chapitre 2`, `step 2`, or `Appendix A` rank matching section payloads before body-text mentions and other sections of the same type. Explicit codes such as `REF-12` compare both their letter prefix and number; code ranges are expanded for ranking. For multi-criterion questions, distinctive query terms are weighted by their frequency in the candidate passages, and source selection seeks coverage of those terms rather than relying on one highest-ranked passage. Other questions receive only a small ranking preference for matching section-title words; they can still return passages from other sections. The configured dense-score threshold and filters remain in effect.

## 3.2 Assistant context and generated answers

For an ordinary question, the assistant keeps its existing three-source selection. It continues past duplicate matches until it has three distinct source groups. For a question combining a section/code reference with other content terms, it balances matches from the requested section or code with the best hybrid-ranked passages, with a small lexical preference for rarer query terms, and can provide up to eight groups. The first group keeps its contiguous section context; subsequent groups use a short excerpt and include an adjacent chunk only when a sentence or table line crosses the chunk boundary. A source group uses document ID, section path, and `chunk_index`, so noncontiguous sections with the same title are not joined. Contiguous subsections sharing a parent are included in the same group. Chunks are restored to index order, repeated overlap text is removed, and expanded context is capped at approximately 3,000 characters without cutting a table row. If a match has no section, only its immediately preceding and following chunks are considered. Source metadata includes its title, section, page list, and document link; only the number, title, section, page, and text are sent to the LLM.

Unless a question names an explicit code or clearly expects one answer or an explanation (`quelle est`, `comment`, `explique`, ...), the assistant also looks for a complete list. It compares every table row of the three best documents with the question's words, keeps the matching rows of the best document (up to 6,000 characters), and puts them first among the sources. A shortened list states how many rows were kept, and code ranges such as `US-56 à US-58` are written out for the model.

When a question quotes the exact title of a document, the search is limited to that document and ignores the score threshold.

The page keeps the last three exchanges and sends them with each question. The last 20 exchanges are also kept in the Django session, without the source texts, so that the conversation is shown again on every page until logout or `POST /documents/assistant/reset/`. `rewrite_question` in `rag/llm.py` turns a follow-up into a standalone question before the search. If that call fails, the question is searched as typed.

The LLM client sends an OpenAI-compatible `POST /chat/completions` request with a source-only system prompt that asks it to answer in the question's language (including French or English), cross-reference sources with citations, and note when their coverage may be incomplete. It uses temperature `0.1` and a maximum of 800 output tokens. The prompt budget reserves room for that output; if necessary, the last sources are removed until the input is within the approximate 5,000-token request budget. Groq Qwen models receive `reasoning_effort=none`; `openai/gpt-oss` models receive `reasoning_effort=low` and `include_reasoning=false`. The client does not log keys, questions, source passages, or answers.

Email addresses and supported international, Tunisian, and French telephone formats are replaced with numbered placeholders and restored in the answer. Dates, amounts, IP addresses, and identifiers such as `US-24` are retained. If the provider stops at its output limit, the answer includes an incomplete-response warning. Invalid citations are removed, including invalid members of grouped citations. A missing key, refusal, timeout, network failure, non-success HTTP response, or empty completion results in a retrieval-excerpt fallback; a 429 response displays a quota warning. These conditions do not prevent Django from starting. The assistant accepts at most 10 valid questions per user per minute. An administrator-only LLM demonstration endpoint is available at `POST /documents/assistant/demo/`; it uses a fixed demonstration source and does not query Qdrant.

The FastEmbed model cache is persisted in the named Docker volume `dochub_fastembed_cache`, mounted at `/var/cache/fastembed`. These changes do not alter the vector schema or collection. Reindex documents processed before table-aware row chunking so complete rows and repeated table headers are represented in their chunks; `reindex_rag` only replaces/deletes chunks for documents it successfully processes. Older points without section metadata use the adjacent-chunk fallback.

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

The first request that uses RAG may take longer while FastEmbed downloads and initializes both models. Qdrant's collection is created automatically when indexing or searching, using a 384-dimensional cosine dense vector and a sparse vector configured for BM25 IDF.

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

Use this after configuring RAG for the first time, changing chunking settings, table or heading detection, or recovering an index:

```bash
docker compose exec web python manage.py reindex_rag
```

The command prints a success/error summary and logs failures per document. It can be rerun: document chunk IDs are deterministic, current chunks are upserted, and stale chunks are removed only for each successfully reindexed document. Documents not processed by this command are not deleted or rewritten in Qdrant. The collection and vector schema are unchanged. Inspect both the command output and web logs; a completed command can still report individual failures.

Index writes wait up to 60 seconds. If a slow connection still times out, use smaller batches: `docker compose exec -e RAG_BATCH_SIZE=16 web python manage.py reindex_rag`.

Use one collection per database. Points are keyed by document ID, so two developers sharing a collection would overwrite each other's documents.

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
docker compose exec web python manage.py test DocumentApp --settings=insighthub.settings_test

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
| Collection schema mismatch | The configured collection may use the previous dense-only schema or a different vector configuration. Choose a new `QDRANT_COLLECTION` name and run `reindex_rag`; do not delete or modify the old collection to resolve this. |
| A document upload succeeds but no passages appear | Check `docker compose logs web`; verify the file extension is supported and the PDF contains extractable text. Run `reindex_rag` after fixing the source or configuration. |
| Assistant reports no relevant content | Confirm the document is indexed, test a query using `rag_probe`, and review `RAG_MIN_SCORE` and the relevance thresholds. |
| Port 8000 or 1521 is already occupied | Set `WEB_HOST_PORT` or `ORACLE_HOST_PORT` in `.env`, then recreate the affected service. |

## 8. Where to make changes

- **Extraction and supported formats:** `rag/extractor.py`
- **Chunking and overlap rules:** `rag/chunker.py`
- **Dense/sparse embeddings, Qdrant schema, and indexing:** `rag/embedder.py`
- **DocHub document indexing/deletion:** `DocumentApp/rag.py` and `DocumentApp/signals.py`
- **Search ranking and response formatting:** `DocumentApp/rag_search.py`
- **Assistant request handling:** `DocumentApp/assistant_views.py`
- **Backfill and diagnostics:** `DocumentApp/management/commands/reindex_rag.py` and `rag_probe.py`
- **Configuration template:** `.env.example`

When modifying ingestion or ranking, run `docker compose exec web python manage.py test DocumentApp --settings=insighthub.settings_test` and verify a real indexed document against the configured Qdrant cluster.
