from pydantic import BaseModel, Field
from src.constants.job_state import JobState


class RunInput(BaseModel):
    parameter: int = Field(strict=True, ge=1)
    # 指定要钉住的版本；不传则使用当前生效版。
    version_id: int | None = Field(default=None)
    # 针对试运行版本的试跑，成功转正、失败退回。
    trial: bool = Field(default=False)


class RunEntry(BaseModel):
    id: int
    case_id: int
    version_id: int | None
    case_title: str
    version_number: int | None
    version_status: str | None
    version_digest: str | None
    status: JobState
    parameter: int
    actor: str
    pinned: int
    promotion: str | None
    created_at: int
    finished_at: int | None
    result: dict | None
    failure: str | None
    digest: str | None
