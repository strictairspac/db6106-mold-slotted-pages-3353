from time import time

from fastapi import HTTPException
from sqlalchemy import insert, select

from src.constants.job_state import JobState
from src.constants.version_state import VersionStatus
from src.domain.scenario import CONFIG
from src.models.cases import cases
from src.models.runs import runs
from src.models.versions import case_versions
from . import audit, cases as case_service, versions as version_service


def query():
    return (
        select(runs, cases.c.title.label("case_title"), case_versions.c.number.label("version_number"),
               case_versions.c.status.label("version_status"), case_versions.c.digest.label("version_digest"))
        .join(cases, cases.c.id == runs.c.case_id)
        .outerjoin(case_versions, case_versions.c.id == runs.c.version_id)
    )


def get(db, run_id):
    run = db.execute(query().where(runs.c.id == run_id)).mappings().first()
    if run is None:
        raise HTTPException(404, "执行批次不存在")
    return dict(run)


def list_entries(db):
    return [dict(row) for row in db.execute(query().order_by(runs.c.id.desc()).limit(100)).mappings()]


def enqueue(db, case_id, parameter, actor, version_id=None, trial=False):
    if parameter > CONFIG["max_parameter"]:
        raise HTTPException(422, f"参数不能超过 {CONFIG['max_parameter']}")
    case_service.get(db, case_id)

    if version_id is None:
        # 常规接单：钉住当前生效版；没有生效版（尚未验过）则要求显式试跑。
        version = version_service.active_version(db, case_id)
        if version is None:
            pending = db.execute(
                select(case_versions).where(
                    case_versions.c.case_id == case_id,
                    case_versions.c.status == VersionStatus.PENDING,
                ).order_by(case_versions.c.number)
            ).mappings().first()
            if pending is None:
                raise HTTPException(409, "该资料还没有可用版本，请先登记并试跑")
            raise HTTPException(409, "生效版本尚在试运行，请用试跑提交校验")
        promotion = None
    else:
        version = version_service.get(db, version_id)
        if version["case_id"] != case_id:
            raise HTTPException(422, "版本不属于该变更单")
        if version["status"] not in (VersionStatus.ACTIVE, VersionStatus.PENDING):
            raise HTTPException(409, "该版本已结案，不能再提交批次")
        # 试运行批次才驱动版本转正；生效版上的普通批次不改版本状态。
        promotion = "trial" if trial or version["status"] == VersionStatus.PENDING else None

    change = db.execute(insert(runs).values(
        case_id=case_id, version_id=version["id"], status=JobState.QUEUED, parameter=parameter,
        actor=actor, pinned=1, promotion=promotion, created_at=int(time()),
    ))
    run_id = change.inserted_primary_key[0]
    audit.record(db, "enqueue", actor, "run", run_id)
    return get(db, run_id)
