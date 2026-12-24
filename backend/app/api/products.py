"""POST /api/v1/products/resolve（FR-001）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.schemas.products import ProductCandidateOut, ResolveRequest, ResolveResponse
from app.services.products import ProductService
from app.api.deps import get_product_service

router = APIRouter(prefix="/api/v1", tags=["products"])


@router.post("/products/resolve", response_model=ResolveResponse)
async def resolve_product(
    payload: ResolveRequest,
    service: ProductService = Depends(get_product_service),
) -> ResolveResponse:
    result = await service.resolve(payload.query)
    return ResolveResponse(
        candidates=[
            ProductCandidateOut(
                name=c.name,
                website_url=c.website_url,
                category=c.category,
                one_liner=c.one_liner,
                confidence=c.confidence,
            )
            for c in result.candidates
        ],
        needs_disambiguation=result.needs_disambiguation,
        translated_query=result.translated_query,
    )
