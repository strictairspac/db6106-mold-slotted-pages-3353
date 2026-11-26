from time import time

from fastapi import HTTPException
from sqlalchemy import func, insert, select, update

from src.constants.version_state import VersionStatus
from src.domain import scenario
from src.models.cases import cases
from src.models.versions import case_versions
from src.utils.serial import content_digest
from . import audit


def get(db, version_id):
    row = db.execute(
        select(case_versions).where(case_versions.c.id == version_id)
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "变更单版本不存在")
    return dict(row)


def list_for_case(db, case_id):
    return [dict(row) for row in db.execute(
        select(case_versions)
        .where(case_versions.c.case_id == case_id)
        .order_by(case_versions.c.number)
    ).mappings()]


def active_version(db, case_id):
    row = db.execute(
        select(case_versions)
        .where(case_versions.c.case_id == case_id, case_versions.c.status == VersionStatus.ACTIVE)
        .order_by(case_versions.c.number.desc())
    ).mappings().first()
    return dict(row) if row else None


def _next_number(db, case_id):
    current = db.scalar(
        select(func.coalesce(func.max(case_versions.c.number), 0))
        .where(case_versions.c.case_id == case_id)
    )
    return int(current) + 1


def create_initial(db, case_id, payload, actor):
    """新资料登记时落第一版，直接生效。"""
    db.execute(insert(case_versions).values(
        case_id=case_id, number=1, status=VersionStatus.ACTIVE, payload=payload,
        digest=content_digest(payload), created_by=actor, created_at=int(time()),
        verified_at=int(time()), note="资料登记首版",
    ))


def submit_revision(db, case_id, payload, note, actor):
    """登记一份更正，进入试运行校验；旧生效版保持接单不中断。

    副本在这里做同步结构校验：活槽越界、重叠或备注解不出来会抛
    :class:`ValueError`，由路由层转成 422 整份退回，不产生任何版本。
    """
    case = db.execute(select(cases.c.id).where(cases.c.id == case_id)).first()
    if case is None:
        raise HTTPException(404, "资料不存在")
    try:
        scenario.validate(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    number = _next_number(db, case_id)
    change = db.execute(insert(case_versions).values(
        case_id=case_id, number=number, status=VersionStatus.PENDING, payload=payload,
        digest=content_digest(payload), created_by=actor, created_at=int(time()), note=note,
    ))
    version_id = change.inserted_primary_key[0]
    audit.record(db, "submit_version", actor, "version", version_id)
    return get(db, version_id)


def promote(db, version_id, actor):
    """校验通过才转正：当前生效版退役，本版生效。幂等。"""
    version = get(db, version_id)
    if version["status"] == VersionStatus.ACTIVE:
        return version
    if version["status"] != VersionStatus.PENDING:
        raise HTTPException(409, "只有试运行中的版本可以转正")
    now = int(time())
    db.execute(
        update(case_versions)
        .where(
            case_versions.c.case_id == version["case_id"],
            case_versions.c.status == VersionStatus.ACTIVE,
        )
        .values(status=VersionStatus.RETIRED, verified_at=now)
    )
    db.execute(
        update(case_versions)
        .where(case_versions.c.id == version_id)
        .values(status=VersionStatus.ACTIVE, verified_at=now)
    )
    audit.record(db, "promote_version", actor, "version", version_id)
    return get(db, version_id)


def reject(db, version_id, reason, actor):
    """更正失败：版本标记拒绝并永久保留，旧版继续生效。幂等。"""
    version = get(db, version_id)
    if version["status"] == VersionStatus.REJECTED:
        return version
    if version["status"] != VersionStatus.PENDING:
        raise HTTPException(409, "只有试运行中的版本可以退回")
    db.execute(
        update(case_versions).where(case_versions.c.id == version_id)
        .values(status=VersionStatus.REJECTED, note=(reason[:420] if reason else "试运行未通过"))
    )
    audit.record(db, "reject_version", actor, "version", version_id)
    return get(db, version_id)
