"""GET /api/wasted: clips with nothing in them, camera by camera.

?days=7 | ?start=2026-12-01&end=2026-12-07 | neither, for everything.
"""

import datetime

from fastapi import APIRouter, HTTPException, Query, Request

from ..ai import gave_up, service
from ..ai import store as ai_store
from . import counting

router = APIRouter(prefix="/api/wasted", tags=["wasted"])


@router.get("")
def get_wasted(request: Request,
               days: int | None = Query(None, ge=1, le=3660),
               start: datetime.date | None = None,
               end: datetime.date | None = None):
    store = getattr(request.app.state, "clip_store", None)
    if store is None:
        raise HTTPException(503, "The clip list is not ready yet.")
    return counting.report(
        store.all_clips(), service.get_record, gave_up.load(),
        ai_store.load_settings()["blocked_tags"],
        days=days, start=start, end=end)
