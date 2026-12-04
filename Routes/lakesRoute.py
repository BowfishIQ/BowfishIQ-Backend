from typing import Optional

from fastapi import APIRouter, Body, Query

from Models.Lakes import LakesModel, LakesUpdateModel
from Services import lakesService

router = APIRouter(tags=["LAKE MANAGEMENT"])


@router.patch("/lake/{lake_id}/watch-list")
def toggle_lake_watch_list(lake_id: str):
    """Toggle only is_watch_list using lakes._id. No body or other parameters.

    Missing/null watch-list status defaults to false; the first call sets true.
    The flag is independent of is_favorite. Soft-deleted lakes are excluded.
    """
    return lakesService.toggle_lake_watch_list(lake_id)


@router.patch("/lake/{lake_id}/favorite")
def toggle_lake_favorite(lake_id: str):
    """Toggle only is_favorite using lakes._id. No body or other parameters.

    Missing/null favorite status defaults to false, so the first call sets true.
    Each subsequent call flips the saved boolean. Soft-deleted lakes are excluded.
    """
    return lakesService.toggle_lake_favorite(lake_id)


@router.post("/lakes/")
def create_lake(lake: LakesModel = Body(...)):
    return lakesService.create_lake(lake)


@router.get("/lakes/{page}")
def get_lakes(
    page: int,
    limit: int = 10,
    status: Optional[int] = None,
    search_query: Optional[str] = None,
    user_id: Optional[str] = None,
    is_favorite: Optional[bool] = Query(default=None, description="true: favorites; false: non-favorites including older unset values; omit: all lakes"),
    is_watch_list: Optional[bool] = Query(default=None, description="true: watched lakes; false: unwatched including older unset values; omit: all lakes"),
):
    return lakesService.get_lakes(page, limit, status, search_query, user_id, is_favorite, is_watch_list)


@router.get("/lake/{lake_id}")
def get_lake(lake_id: str, user_id: Optional[str] = None):
    return lakesService.get_lake_by_id(lake_id, user_id)


@router.put("/lake/{lake_id}")
def update_lake(
    lake_id: str,
    lake: LakesUpdateModel = Body(...),
    user_id: str = Query(..., min_length=1, pattern=r"\S"),
):
    return lakesService.update_lake(lake_id, lake, user_id)


@router.delete("/lake/{lake_id}")
def delete_lake(
    lake_id: str,
    user_id: str = Query(..., min_length=1, pattern=r"\S"),
):
    return lakesService.delete_lake(lake_id, user_id)
