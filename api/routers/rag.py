"""
Recipe upload, status, deletion and search.

Upload returns 202 with a status row rather than 201 with a result: indexing
happens in a worker, so the file is accepted here and becomes searchable a few
seconds later. The client polls ``GET /recipes/{id}``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from cruds.recipe_document import RecipeDocumentCRUD
from dependencies.auth_deps import get_current_user
from dependencies.rate_limit_deps import enforce_expensive_rate_limit
from dependencies.recipe_deps import (
    get_recipe_document_crud,
    get_recipe_retriever,
    get_recipe_service,
)
from models.user import User
from observability.logger import logger
from rags.parsers import ParseError, UnsupportedFileType
from rags.retriever import RecipeRetriever, SearchOutcome
from schemas.recipe import (
    FacetValue,
    RecipeCitation,
    RecipeDocumentOut,
    RecipeSearchHit,
    RecipeSearchRequest,
    RecipeSearchResponse,
    UploadAccepted,
    VisibilityLiteral,
)
from services.recipe_service import RecipeService, UploadTooLarge

router = APIRouter(prefix="/recipes", tags=["recipes"])


def _to_response(query: str, outcome: SearchOutcome) -> RecipeSearchResponse:
    return RecipeSearchResponse(
        query=query,
        count=len(outcome.hits),
        total_chunks_matched=outcome.total,
        used_semantic_ranker=outcome.used_semantic,
        results=[
            RecipeSearchHit(
                document_id=hit.document_id,
                title=hit.title,
                content=hit.content,
                section=hit.section,
                score=hit.score,
                reranker_score=hit.reranker_score,
                cuisine=hit.cuisine,
                diet_tags=hit.diet_tags,
                allergens=hit.allergens,
                prep_minutes=hit.prep_minutes,
                servings=hit.servings,
                citation=RecipeCitation(
                    document_id=hit.document_id,
                    title=hit.title,
                    filename=hit.filename,
                    owner_display_name=hit.owner_display_name,
                ),
            )
            for hit in outcome.hits
        ],
        facets={
            name: [
                FacetValue(value=entry.get("value"), count=entry.get("count", 0))
                for entry in entries
            ]
            for name, entries in (outcome.facets or {}).items()
        },
    )


@router.post(
    "/upload",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    # Every accepted upload costs embeddings and may cost an OCR page, so this
    # carries the small allowance on top of the router's general one.
    #
    # It does NOT save the process from reading the body first: FastAPI awaits
    # `request.form()` before it solves dependencies, so a refused caller's ten
    # megabytes are received and spooled, and only then answered with a 429.
    # Guarding that would mean middleware, which cannot see a validated
    # principal - so the flood guard, if one is ever wanted, is a proxy's job.
    dependencies=[Depends(enforce_expensive_rate_limit)],
    summary="Upload a recipe file",
    description=(
        "Stores the file and queues it for indexing. Returns immediately; "
        "parsing, metadata extraction and embedding happen in a worker. Poll "
        "GET /recipes/{document_id} for status."
    ),
)
async def upload_recipe(
    file: Annotated[UploadFile, File()],
    visibility: Annotated[VisibilityLiteral, Form()] = "private",
    user: User = Depends(get_current_user),
    service: RecipeService = Depends(get_recipe_service),
) -> UploadAccepted:
    content = await file.read()

    try:
        document = await service.accept_upload(
            user=user,
            filename=file.filename or "upload",
            content=content,
            content_type=file.content_type,
            visibility=visibility,
        )
    except UploadTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)
        ) from exc
    except UnsupportedFileType as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        ) from exc
    except ParseError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception:
        logger.exception("Upload failed for user %s", user.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not store the file"
        ) from None

    return UploadAccepted(document=RecipeDocumentOut.model_validate(document))


@router.get(
    "",
    response_model=list[RecipeDocumentOut],
    summary="List your uploads",
)
async def list_recipes(
    user: User = Depends(get_current_user),
    crud: RecipeDocumentCRUD = Depends(get_recipe_document_crud),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    document_status: str | None = Query(default=None, alias="status"),
) -> list[RecipeDocumentOut]:
    documents = await crud.list_for_user(user.id, skip=skip, limit=limit, status=document_status)
    return [RecipeDocumentOut.model_validate(document) for document in documents]


@router.get(
    "/{document_id}",
    response_model=RecipeDocumentOut,
    summary="Upload status",
)
async def get_recipe(
    document_id: str,
    user: User = Depends(get_current_user),
    crud: RecipeDocumentCRUD = Depends(get_recipe_document_crud),
) -> RecipeDocumentOut:
    # Scoped by user in the query, so a guessed id reveals nothing.
    document = await crud.get_for_user(document_id, user.id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return RecipeDocumentOut.model_validate(document)


@router.post(
    "/{document_id}/retry",
    response_model=RecipeDocumentOut,
    # A retry is a whole ingestion: parse, extract, embed, index, and for a
    # photo an OCR call unless the cache still holds it. Same cost, same
    # allowance.
    dependencies=[Depends(enforce_expensive_rate_limit)],
    summary="Retry a failed ingestion",
)
async def retry_recipe(
    document_id: str,
    user: User = Depends(get_current_user),
    crud: RecipeDocumentCRUD = Depends(get_recipe_document_crud),
    service: RecipeService = Depends(get_recipe_service),
) -> RecipeDocumentOut:
    document = await crud.get_for_user(document_id, user.id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    # Every non-terminal state already has a queue message behind it:
    # `pending` is waiting to be picked up, `processing` is being parsed and
    # embedded, and `ocr` - new, for a photo or a scan - is being read. Adding
    # a second message for any of them means the document is chunked, embedded
    # and uploaded twice, and the two workers' status writes race. `ocr` is the
    # one a user is most likely to reach for, because reading a photo genuinely
    # takes twenty seconds and looks stuck; guarding on `is_terminal` rather
    # than on a list of states means the next status added is covered too.
    if not document.is_terminal:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Still in progress (status: {document.status}); nothing to retry yet",
        )
    return RecipeDocumentOut.model_validate(await service.requeue(document))


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a recipe and its chunks",
)
async def delete_recipe(
    document_id: str,
    user: User = Depends(get_current_user),
    crud: RecipeDocumentCRUD = Depends(get_recipe_document_crud),
    service: RecipeService = Depends(get_recipe_service),
) -> None:
    document = await crud.get_for_user(document_id, user.id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    await service.delete(document)


@router.post(
    "/search",
    response_model=RecipeSearchResponse,
    summary="Search your recipes",
    description=(
        "Hybrid keyword + vector search over your own uploads, optionally "
        "including public ones. Your recorded allergies are excluded by "
        "default."
    ),
)
async def search_recipes(
    payload: RecipeSearchRequest,
    user: User = Depends(get_current_user),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
) -> RecipeSearchResponse:
    exclude = list(payload.exclude_allergens)
    if payload.apply_my_allergies:
        # Added server-side from the database. A client cannot drop an allergy
        # out of the filter by omitting it from the request.
        exclude += user.allergy_labels

    try:
        outcome = await retriever.user_recipes(
            str(user.id),
            payload.query,
            top_k=payload.top_k,
            include_public=payload.include_public,
            exclude_allergens=exclude,
            cuisines=payload.cuisines,
            diet_tags=payload.diet_tags,
            meal_types=payload.meal_types,
            sections=payload.sections,
            max_prep_minutes=payload.max_prep_minutes,
        )
    except Exception:
        logger.exception("Recipe search failed for user %s", user.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Search is unavailable"
        ) from None

    return _to_response(payload.query, outcome)


@router.get(
    "/public/search",
    response_model=RecipeSearchResponse,
    summary="Browse public recipes",
)
async def search_public_recipes(
    q: str = Query(min_length=1, max_length=400),
    top_k: int = Query(default=10, ge=1, le=25),
    include_facets: bool = Query(default=False),
    apply_my_allergies: bool = Query(default=True),
    user: User = Depends(get_current_user),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
) -> RecipeSearchResponse:
    try:
        outcome = await retriever.public_recipes(
            q,
            top_k=top_k,
            include_facets=include_facets,
            exclude_allergens=user.allergy_labels if apply_my_allergies else [],
        )
    except Exception:
        logger.exception("Public recipe search failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Search is unavailable"
        ) from None

    return _to_response(q, outcome)
