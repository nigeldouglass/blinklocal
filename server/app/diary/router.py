"""GET /api/diary: the wildlife diary's figures for a period.

?days=7 | ?start=2026-12-01&end=2026-12-07 | neither, for everything.
&animal=hedgehog narrows it to one animal and lists its visits.
"""

import datetime

from fastapi import APIRouter, HTTPException, Query, Request

from ..clips import services
from . import counting

router = APIRouter(prefix="/api/diary", tags=["diary"])


@router.get("")
def get_diary(request: Request,
              days: int | None = Query(None, ge=1, le=3660),
              start: datetime.date | None = None,
              end: datetime.date | None = None,
              animal: str | None = None):
    store = getattr(request.app.state, "clip_store", None)
    if store is None:
        raise HTTPException(503, "The clip list is not ready yet.")
    if animal is not None and animal not in counting.ANIMALS + (counting.UNSURE,):
        raise HTTPException(404, "The diary doesn't know that animal.")
    clips = services.list_clips(store, limit=0)["clips"]
    return counting.diary(clips, days=days, start=start, end=end, animal=animal)
