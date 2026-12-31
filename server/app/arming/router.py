"""REST endpoints for arming.

  GET    /api/arming                       state of the system and cameras
  PUT    /api/arming/system/{id}           {"armed": true}   admin
  PUT    /api/arming/camera/{id}           {"armed": true}   admin
  GET    /api/arming/schedule              the weekly rules and the log
  PUT    /api/arming/schedule              {"enabled": true} admin
  POST   /api/arming/schedule/rules        add a rule        admin
  PUT    /api/arming/schedule/rules/{id}   change fields     admin
  DELETE /api/arming/schedule/rules/{id}                     admin

A change answers 202 at once; "waiting" in GET says it is not over.
"""

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from ..account import auth
from . import schedule, service, store


class Change(BaseModel):
    armed: StrictBool


class Enabled(BaseModel):
    enabled: StrictBool


class Rule(BaseModel):
    enabled: StrictBool | None = None
    target: str | None = Field(default=None, max_length=80)
    days: list[int] | None = Field(default=None, max_length=7)
    time: str | None = Field(default=None, max_length=5)
    armed: StrictBool | None = None


def create_router(controller) -> APIRouter:
    router = APIRouter(prefix="/api/arming", tags=["arming"])

    def next_action():
        found = schedule.upcoming(store.get_schedule(), time.time())
        return {"at": found[0], "armed": found[1]["armed"]} if found else None

    def change(target: str, armed: bool, user: dict) -> dict:
        try:
            controller.start(target, armed, user.get("name") or user.get("email")
                             or "An admin")
        except service.NotAvailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except service.UnknownTarget as exc:
            raise HTTPException(404, str(exc)) from exc
        except service.Waiting as exc:
            raise HTTPException(409, str(exc)) from exc
        return state()

    @router.get("")
    def state() -> dict:
        return {**controller.snapshot(), "next": next_action()}

    @router.put("/system/{network_id}", status_code=202)
    def system(network_id: str, body: Change,
               user: dict = Depends(auth.require_admin)) -> dict:
        return change(f"system:{network_id}", body.armed, user)

    @router.put("/camera/{camera_id}", status_code=202)
    def camera(camera_id: str, body: Change,
               user: dict = Depends(auth.require_admin)) -> dict:
        return change(f"camera:{camera_id}", body.armed, user)

    @router.get("/schedule")
    def get_schedule() -> dict:
        return {**store.get_schedule(), "log": store.recent(), "next": next_action()}

    @router.put("/schedule", dependencies=[Depends(auth.require_admin)])
    def put_schedule(body: Enabled) -> dict:
        store.set_enabled(body.enabled)
        return get_schedule()

    def save(body: Rule, rule_id=None) -> dict:
        patch = body.model_dump(exclude_none=True)
        target = patch.get("target", "system")
        if target != "system":
            try:
                if not target.startswith("camera:"):
                    raise service.UnknownTarget("Choose the system or a camera.")
                controller._find(target)
            except service.UnknownTarget as exc:
                raise HTTPException(400, str(exc)) from exc
            except service.NotAvailable:
                pass        # it is checked again when it is due
        try:
            store.save_rule(patch, rule_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "That time has been removed.") from exc
        return get_schedule()

    @router.post("/schedule/rules", dependencies=[Depends(auth.require_admin)])
    def add_rule(body: Rule) -> dict:
        return save(body)

    @router.put("/schedule/rules/{rule_id}",
                dependencies=[Depends(auth.require_admin)])
    def put_rule(rule_id: str, body: Rule) -> dict:
        return save(body, rule_id)

    @router.delete("/schedule/rules/{rule_id}",
                   dependencies=[Depends(auth.require_admin)])
    def delete_rule(rule_id: str) -> dict:
        try:
            store.delete_rule(rule_id)
        except KeyError as exc:
            raise HTTPException(404, "That time has been removed.") from exc
        return get_schedule()

    return router
