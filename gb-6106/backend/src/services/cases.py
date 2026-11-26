from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import insert, select

from src.constants.version_state import VersionStatus
from src.domain import scenario
from src.models.cases import cases
from src.models.versions import case_versions
from . import versions as version_service
from .audit import record


def _version_markers(db, case_id):
    rows = db.execute(
        select(case_versions.c.id, case_versions.c.number, case_versions.c.status)
        .where(case_versions.c.case_id == case_id)
    ).mappings().all()
    active = next((r["number"] for r in rows if r["status"] == VersionStatus.ACTIVE), None)
    pending = max((r["number"] for r in rows if r["status"] == VersionStatus.PENDING), default=None)
    return active, pending


def _enrich(db, entry):
    entry = dict(entry)
    entry["active_version"], entry["pending_version"] = _version_markers(db, entry["id"])
    return entry


def get(db, case_id):
    entry = db.execute(select(cases).where(cases.c.id == case_id)).mappings().first()
    if entry is None:
        raise HTTPException(404, "资料不存在")
    return _enrich(db, entry)


def list_entries(db):
    entries = [dict(row) for row in db.execute(select(cases).order_by(cases.c.id.desc()).limit(100)).mappings()]
    return [_enrich(db, entry) for entry in entries]


def create(db, data, actor):
    try:
        scenario.validate(data.payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    change = db.execute(insert(cases).values(
        **data.model_dump(), code=f"CASE-{uuid4().hex[:12].upper()}", created_by=actor
    ))
    case_id = change.inserted_primary_key[0]
    # 首版同样先试运行，验过才转正；没有通过的版本前旧资料不受影响。
    version_service.submit_revision(db, case_id, data.payload, "资料登记首版", actor)
    record(db, "create_case", actor, "case", case_id)
    return get(db, case_id)
