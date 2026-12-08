"""Recipe upload and search over Azure AI Search."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from config.logger import logger
from dependencies.auth_deps import get_current_user
from dependencies.service_deps import get_recipe_indexer, get_recipe_retriever
from models.user import User
from rags.indexer import RecipeIndexer
from rags.retriever import RecipeRetriever

router = APIRouter(prefix="/recipes", tags=["recipes"])

# Uploads are user-supplied text files; cap the size so one request cannot
# exhaust memory or the embedding budget.
MAX_UPLOAD_BYTES = 2 * 1024 * 1024


@router.post("/upload", status_code=status.HTTP_201_CREATED, summary="Upload a recipe file")
async def upload_recipe(
    file: Annotated[UploadFile, File()],
    visibility: Annotated[Literal["private", "org", "public"], Form()] = "private",
    user: User = Depends(get_current_user),
    indexer: RecipeIndexer = Depends(get_recipe_indexer),
) -> dict:
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds {MAX_UPLOAD_BYTES // 1024 // 1024} MB",
        )
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")

    try:
        return await indexer.ingest(
            user_id=str(user.id),
            display_name=user.display_name,
            filename=file.filename or "upload",
            content=content,
            visibility=visibility,
        )
    except Exception:
        logger.exception("Ingestion failed for user %s", user.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not index the file"
        ) from None


@router.get("/mine", summary="Search your own recipes")
async def search_mine(
    q: str,
    top_k: int = 5,
    user: User = Depends(get_current_user),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
) -> dict:
    hits = await retriever.user_recipes(str(user.id), q, top_k=min(top_k, 25))
    return {"query": q, "count": len(hits), "results": hits}


@router.get("/public", summary="Browse public recipes")
async def search_public(
    q: str,
    top_k: int = 10,
    _user: User = Depends(get_current_user),
    retriever: RecipeRetriever = Depends(get_recipe_retriever),
) -> dict:
    hits = await retriever.public_recipes(q, top_k=min(top_k, 25))
    return {"query": q, "count": len(hits), "results": hits}
