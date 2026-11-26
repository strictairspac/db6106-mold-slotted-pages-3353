import logging
from time import time

from sqlalchemy import select, update

from src.config.resources import engine
from src.constants.job_state import JobState
from src.constants.version_state import VersionStatus
from src.domain import scenario
from src.models.cases import cases
from src.models.runs import runs
from src.models.versions import case_versions
from src.services import versions as version_service
from src.services.audit import record
from src.utils.serial import content_digest

logger = logging.getLogger(__name__)


def _load_version(db, task):
    if task["version_id"] is None:
        # 兼容没有版本列的旧队列项，回退到资料当前 payload。
        payload = db.scalar(select(cases.c.payload).where(cases.c.id == task["case_id"]))
        return payload, None
    row = db.execute(
        select(case_versions).where(case_versions.c.id == task["version_id"])
    ).mappings().one()
    return row["payload"], dict(row)


def service_one():
    with engine.begin() as db:
        statement = (
            select(runs).where(runs.c.status == JobState.QUEUED).order_by(runs.c.id)
            .limit(1).with_for_update(skip_locked=True)
        )
        task = db.execute(statement).mappings().first()
        if task is None:
            return False
        payload, version = _load_version(db, task)
        try:
            result = scenario.run(payload, task["parameter"], db, version)
            output = {"status": JobState.DONE, "result": result, "digest": content_digest(result)}
        except Exception as exc:
            # Let the failed database transaction roll back before persisting the error.
            raise JobFailure(task["id"], exc) from exc
        finish(db, task["id"], output)
        # 验过才给新批用。同一版本可能有多个并行试跑，只有仍处试运行时才转正，
        # 已被其他试跑结案（生效/退回）的版本不再重复操作。
        if task["promotion"] == "trial" and version is not None:
            current = version_service.get(db, version["id"])
            if current["status"] == VersionStatus.PENDING:
                version_service.promote(db, version["id"], "worker")
        return True


class JobFailure(Exception):
    def __init__(self, run_id, cause, version_id=None):
        super().__init__(str(cause))
        self.run_id = run_id
        self.cause = cause
        self.version_id = version_id


def fail(job_failure):
    with engine.begin() as db:
        run_id = job_failure.run_id
        statement = select(runs).where(runs.c.id == run_id).with_for_update()
        task = db.execute(statement).mappings().first()
        if task is None or task["status"] != JobState.QUEUED:
            return
        cause = job_failure.cause
        if isinstance(cause, (ValueError, TypeError, KeyError, OverflowError)):
            reason = str(cause) or "输入资料或批次参数不符合要求"
        else:
            reason = "处理失败，请检查 worker 日志"
        finish(db, run_id, {"status": JobState.FAILED, "failure": reason[:320]})
        # 更正失败时保留旧版：仅当版本仍处试运行时才退回，不动当前生效版。
        if task["promotion"] == "trial" and task["version_id"] is not None:
            current = version_service.get(db, task["version_id"])
            if current["status"] == VersionStatus.PENDING:
                version_service.reject(db, task["version_id"], reason, "worker")


def finish(db, run_id, output):
    db.execute(update(runs).where(runs.c.id == run_id).values(**output, finished_at=int(time())))
    record(db, str(output["status"]), "worker", "run", run_id)
