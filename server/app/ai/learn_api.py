"""/api/ai/learned: what corrections have taught the AI, for admins.

    GET  /learned          the lessons for each camera, and the words sent
    POST /learned/forget   drop one ({camera, wrong, right})
    POST /learned/clear    drop them all

The on/off switch is "learn_corrections" in the AI settings.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..account import auth
from . import learn, service, store

router = APIRouter(prefix="/learned", dependencies=[Depends(auth.require_admin)])


class Lesson(BaseModel):
    camera: str = Field(min_length=1, max_length=200)
    wrong: str = Field(default="", max_length=40)
    right: str = Field(default="", max_length=40)


@router.get("")
def learned():
    settings = store.load_settings()
    return {
        "on": settings["learn_corrections"],
        "online": bool(store.online_service(store.resolve_model(settings))),
        "min_times": learn.MIN_TIMES, "max_notes": learn.MAX_NOTES,
        "max_age_days": learn.MAX_AGE_DAYS,
        "cameras": [{"camera": name, "lessons": rows, "note": learn.as_note(rows)}
                    for name, rows in learn.lessons().items()],
    }


@router.post("/forget")
def forget(lesson: Lesson):
    if not (lesson.wrong or lesson.right):
        raise HTTPException(400, "Say which correction to remove")
    learn.forget(lesson.camera, lesson.wrong, lesson.right, service._now())
    return learned()


@router.post("/clear")
def clear():
    learn.forget_all(service._now())
    return learned()
