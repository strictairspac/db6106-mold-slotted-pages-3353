from pydantic import BaseModel, Field
from src.constants.version_state import VersionStatus


class VersionInput(BaseModel):
    payload: dict
    note: str = Field(default="", max_length=420)


class VersionEntry(BaseModel):
    id: int
    case_id: int
    number: int
    status: VersionStatus
    digest: str
    created_by: str
    created_at: int
    verified_at: int | None
    note: str | None
