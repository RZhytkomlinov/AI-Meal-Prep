# ADR 0004: Ingestion is asynchronous, and OCR is a fallback inside it

**Status:** accepted · **Date:** 2026-12-14

## Context

Uploading a recipe means parsing a file, splitting it into chunks, tagging
allergens, asking a model for metadata, embedding every chunk and writing them
to a search index. A photograph adds an OCR call on top. End to end that is
seconds at best and twenty of them for a photo, against free-tier services
that throttle.

## Decision

Upload stores the blob, writes a `recipe_document` row and enqueues a message,
then returns **202**. A separate worker process does the work and the client
polls `GET /recipes/{id}`.

OCR is a *fallback*, not a step. `rags/parsers.py` recognises a file with no
text layer - images by magic bytes, a PDF by its text yielding under 50
characters a page - and raises `NeedsOcr`, which `rags/indexer.py` catches at
one point. OCR'd text then goes through exactly the same chunking, tagging,
extraction, embedding and indexing as a `.txt` file; nothing downstream knows
the difference. `parsers.py` stays synchronous and network-free, and a test
enforces that, so the cheap deterministic decision and the paid network call
stay apart.

The API never OCRs. `get_recipe_indexer` builds its indexer with `ocr=None`
deliberately: a request that could OCR is a request that can block for twenty
seconds and bill a page.

## Consequences

- An upload cannot fail slowly in front of a user, and a throttled service
  retries instead of 500-ing.
- A document has a visible lifecycle - `pending`, `processing`, `ocr`,
  `indexed`, `failed` - which the UI polls and can retry. Retry has to guard on
  `is_terminal` rather than a list of statuses: each non-terminal status
  already has a queue message behind it, and re-queueing one has the document
  indexed twice by two racing workers.
- Two things must be refused at *upload* rather than in the worker, because the
  alternative is a guaranteed asynchronous failure: an unsupported type, and an
  image over the OCR size cap. A phone photo is routinely 3-8 MB and F0 refuses
  anything over 4, which is also why the browser downscales to 2048px before
  uploading - the only place that can be done.
- Deleting a document has to delete its cached transcription too. The cache is
  keyed on the file's content hash, which cannot be recomputed once the bytes
  are gone, so the path is recorded on the row while they still exist.

## Alternatives

- **Do it in the request.** Simplest, and makes every upload a 20-second
  request against throttled services with no retry.
- **OCR everything.** Costs a page of a 500-page monthly allowance for files
  that already have text, and loses a PDF's own text layer in the process.
