from fastapi import APIRouter, Depends

from railway.db import connect
from railway.models.duplicates import list_reviews
from railway.schemas import DuplicateVerdictRequest
from railway.security import actor, dispatcher
from railway.services.duplicates import verify_review

router = APIRouter(prefix="/duplicates")


@router.get("")
def reviews(user=Depends(actor)):
    with connect() as db:
        return list_reviews(db)


@router.post("/{review_id}/verdict")
def adjudicate(review_id: int, body: DuplicateVerdictRequest, user=Depends(dispatcher)):
    return verify_review(review_id, body, user)
