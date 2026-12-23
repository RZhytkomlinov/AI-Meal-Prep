"""
Fake Azure clients, so the ingestion pipeline can be tested end to end with
no search service, no storage account and no model.
"""

from __future__ import annotations

from typing import Any

from azure.core.exceptions import ResourceNotFoundError


class FakeAsyncIterator:
    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)

    def __aiter__(self) -> FakeAsyncIterator:
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


class FakeSearchResults(FakeAsyncIterator):
    """Mimics the paged result object, including its awaitable accessors."""

    def __init__(
        self,
        items: list[dict],
        facets: dict | None = None,
        count: int | None = None,
    ) -> None:
        super().__init__(items)
        self._facets = facets or {}
        self._count = count if count is not None else len(items)

    async def get_facets(self) -> dict:
        return self._facets

    async def get_count(self) -> int:
        return self._count


class FakeIndexResult:
    def __init__(self, key: str, succeeded: bool = True, error: str | None = None) -> None:
        self.key = key
        self.succeeded = succeeded
        self.error_message = error


class FakeSearchClient:
    """Records what it was asked to do, so assertions can be made about the
    query that was built rather than only about the result."""

    def __init__(self, documents: list[dict] | None = None) -> None:
        self.existing = documents or []
        self.uploaded: list[dict] = []
        self.deleted: list[dict] = []
        self.search_calls: list[dict] = []
        self.fail_upload_keys: set[str] = set()

    async def search(self, **kwargs: Any) -> FakeSearchResults:
        self.search_calls.append(kwargs)
        select = kwargs.get("select")
        items = self.existing
        if select:
            items = [{k: v for k, v in item.items() if k in select} for item in items]
        return FakeSearchResults(items)

    async def upload_documents(self, documents: list[dict]) -> list[FakeIndexResult]:
        self.uploaded.extend(documents)
        return [
            FakeIndexResult(
                document["id"],
                succeeded=document["id"] not in self.fail_upload_keys,
                error="rejected" if document["id"] in self.fail_upload_keys else None,
            )
            for document in documents
        ]

    async def delete_documents(self, documents: list[dict]) -> list[FakeIndexResult]:
        self.deleted.extend(documents)
        return [FakeIndexResult(document["id"]) for document in documents]

    async def close(self) -> None:
        return None


class FakeBlobStream:
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def readall(self) -> bytes:
        return self._content


class FakeContainerClient:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.deleted: list[str] = []

    async def upload_blob(self, name: str, data: bytes, overwrite: bool = False, **_: Any):
        if name in self.blobs and not overwrite:
            raise RuntimeError("blob exists")
        self.blobs[name] = data
        return {"name": name}

    async def download_blob(self, name: str) -> FakeBlobStream:
        if name not in self.blobs:
            raise ResourceNotFoundError(f"no blob {name}")
        return FakeBlobStream(self.blobs[name])

    async def delete_blob(self, name: str) -> None:
        if name not in self.blobs:
            raise ResourceNotFoundError(f"no blob {name}")
        del self.blobs[name]
        self.deleted.append(name)

    async def close(self) -> None:
        return None


class FakeQueue:
    """In-memory stand-in for the ingestion queue."""

    def __init__(self, fail_on_send: bool = False, fail_on_ping: bool = False) -> None:
        self.sent: list[Any] = []
        self.fail_on_send = fail_on_send
        self.fail_on_ping = fail_on_ping

    async def ping(self) -> None:
        if self.fail_on_ping:
            raise RuntimeError("queue unreachable")

    async def send(self, message: Any) -> None:
        if self.fail_on_send:
            raise RuntimeError("queue unavailable")
        self.sent.append(message)

    async def receive(self, max_messages: int) -> list[Any]:
        return []

    async def complete(self, received: Any) -> None:
        return None

    async def abandon(self, received: Any) -> None:
        return None

    async def aclose(self) -> None:
        return None


class FakeModels:
    """A ``ModelFactory`` stand-in: every structured request returns ``runnable``."""

    def __init__(self, runnable) -> None:
        self.runnable = runnable

    def structured(self, schema, *, temperature: float):
        return self.runnable

    def chat(self, *, temperature: float):
        return self.runnable


class FakeEmbeddings:
    """Deterministic vectors: hash-derived, so results are stable and a
    dimension mismatch can be forced on purpose."""

    def __init__(self, dimensions: int = 1536) -> None:
        self.dimensions = dimensions
        self.document_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    def _vector(self, text: str) -> list[float]:
        seed = sum(ord(character) for character in text) or 1
        return [((seed * (index + 1)) % 1000) / 1000 for index in range(self.dimensions)]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.document_calls.append(list(texts))
        return [self._vector(text) for text in texts]

    async def aembed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return self._vector(text)


class FakeOcrWord:
    def __init__(self, content: str, confidence: float) -> None:
        self.content = content
        self.confidence = confidence


class FakeOcrLine:
    def __init__(self, content: str) -> None:
        self.content = content


class FakeOcrPage:
    def __init__(self, lines: list[str], confidence: float = 0.95) -> None:
        self.lines = [FakeOcrLine(line) for line in lines]
        self.words = [FakeOcrWord(word, confidence) for line in lines for word in line.split()]


class FakeAnalyzeResult:
    def __init__(self, pages: list[FakeOcrPage], content: str = "") -> None:
        self.pages = pages
        self.content = content


class FakePoller:
    def __init__(self, result: Any) -> None:
        self._result = result

    async def result(self) -> Any:
        return self._result


class FakeDocumentIntelligenceClient:
    """Stands in for ``DocumentIntelligenceClient``.

    Records every call, so a test can assert the thing that actually costs
    money - that a born-digital upload never reached the service, and that a
    retry of a photo was served from the cache rather than analysed twice.
    """

    def __init__(self, result: Any = None, *, error: Exception | None = None) -> None:
        self.result = result or FakeAnalyzeResult(
            [FakeOcrPage(["Carbonara", "400g spaghetti", "4 egg yolks"])]
        )
        self.error = error
        self.calls: list[bytes] = []

    async def begin_analyze_document(self, model_id: str, body: Any, **_: Any) -> FakePoller:
        self.calls.append(getattr(body, "bytes_source", b""))
        if self.error is not None:
            raise self.error
        return FakePoller(self.result)

    async def close(self) -> None:
        return None


class FakeTextCategoryAnalysis:
    def __init__(self, category: str, severity: int) -> None:
        self.category = category
        self.severity = severity


class FakeAnalyzeTextResult:
    def __init__(self, severities: dict[str, int] | None = None) -> None:
        self.categories_analysis = [
            FakeTextCategoryAnalysis(category, severity)
            for category, severity in (
                severities or {"Hate": 0, "SelfHarm": 0, "Sexual": 0, "Violence": 0}
            ).items()
        ]


class FakeShieldResponse:
    """A minimal stand-in for ``AsyncHttpResponse``.

    ``text()`` is sync on the real one too - only the body *read* is awaited,
    and ``send_request`` has already done it by the time the response is
    returned without ``stream=True``.
    """

    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        # An Exception payload is raised rather than returned, so a test can
        # produce the one shape the real client does not protect against: a 200
        # whose body will not parse.
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def text(self) -> str:
        return "" if isinstance(self.payload, Exception) else str(self.payload)


class FakeContentSafetyClient:
    """Stands in for ``ContentSafetyClient``.

    Records both kinds of call. Prompt Shields has no generated method in
    ``azure-ai-contentsafety`` 1.0.0, so production code reaches it through
    ``send_request`` with a hand-built ``HttpRequest`` - which means the
    request's path, api-version and body shape are this project's code and not
    the SDK's, and are worth asserting on.
    """

    def __init__(
        self,
        *,
        moderation: Any = None,
        shield: Any = None,
        status_code: int = 200,
        error: Exception | None = None,
    ) -> None:
        self.moderation = moderation if moderation is not None else FakeAnalyzeTextResult()
        self.shield = shield if shield is not None else {}
        self.status_code = status_code
        self.error = error
        self.moderation_calls: list[str] = []
        self.shield_requests: list[Any] = []

    async def analyze_text(self, options: Any, **_: Any) -> Any:
        self.moderation_calls.append(getattr(options, "text", ""))
        if self.error is not None:
            raise self.error
        return self.moderation

    async def send_request(self, request: Any, **_: Any) -> FakeShieldResponse:
        self.shield_requests.append(request)
        if self.error is not None:
            raise self.error
        return FakeShieldResponse(self.shield, self.status_code)

    async def close(self) -> None:
        return None
