"""Office-admin scheduling and accounting preferences on the PDS data disk."""
from pydantic import BaseModel, ConfigDict, Field
from fastapi import HTTPException
from app.services import workspace_revisions as revisions


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    buffer_minutes: int = Field(default=30, ge=0, le=180)
    regular_stops: int = Field(default=3, ge=1, le=8)
    short_stops: int = Field(default=5, ge=1, le=10)
    flex_count: int = Field(default=2, ge=0, le=2)
    group_locations: bool = True
    large_first: bool = True
    release_received_jobs: bool = True
    link_receipt_po: bool = True
    link_slip_tracking: bool = True
    offer_po_send: bool = True


def read(req):
    version,data=revisions.current(req,"operations",Rules().model_dump())
    return {"revision":version,"rules":Rules(**data).model_dump()}


def save(req, revision, rules):
    if rules.short_stops<rules.regular_stops:
        raise HTTPException(422,"Short-stop limit must be at least the regular-stop limit.")
    version,data=revisions.store(req,"operations",revision,rules.model_dump(),Rules().model_dump())
    return {"revision":version,"rules":data}
