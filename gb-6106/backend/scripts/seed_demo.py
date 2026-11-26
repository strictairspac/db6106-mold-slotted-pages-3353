import json
from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert

from migrations.v001_workbench import upgrade as upgrade_v1
from migrations.v002_case_versions import upgrade as upgrade_v2
from src.config.resources import engine
from src.config.settings import DEMO_PASSWORD
from src.constants.roles import Role
from src.constants.version_state import VersionStatus
from src.domain.scenario import FIXTURES
from src.models.cases import cases
from src.models.users import users
from src.models.versions import case_versions
from src.utils.passwords import hash_password
from src.utils.serial import content_digest
from time import time


def insert_new(db, table, key, values):
    if db.dialect.name == "postgresql":
        stmt = pg_insert(table).values(**values).on_conflict_do_nothing(index_elements=[key])
        db.execute(stmt)
    elif db.dialect.name == "sqlite":
        # SQLite 走先查后插，存在即跳过，保证种子幂等。
        exists = db.execute(select(table.c[key]).where(table.c[key] == values[key])).first()
        if exists is None:
            db.execute(table.insert().values(**values))
    else:
        stmt = mysql_insert(table).values(**values).on_duplicate_key_update(**{key: table.c[key]})
        db.execute(stmt)


def setup_schema():
    with engine.begin() as db:
        upgrade_v1(db)
        upgrade_v2(db)


def _backfill_versions(db):
    """为迁移前已存在、还没有任何版本的资料补一份生效首版。"""
    versioned = set(db.execute(select(case_versions.c.case_id).distinct()).scalars())
    rows = db.execute(select(cases)).mappings().all()
    now = int(time())
    for row in rows:
        if row["id"] in versioned:
            continue
        db.execute(case_versions.insert().values(
            case_id=row["id"], number=1, status=VersionStatus.ACTIVE, payload=row["payload"],
            digest=content_digest(row["payload"]), created_by=row["created_by"],
            created_at=now, verified_at=now, note="历史资料回填首版",
        ))


def seed():
    with engine.begin() as db:
        existing = set(db.execute(select(users.c.username)).scalars())
        for role in Role:
            if role.value not in existing:
                insert_new(db, users, "username", {
                    "username": role.value, "role": role.value, "password_hash": hash_password(DEMO_PASSWORD),
                })
        for fixture in FIXTURES:
            insert_new(db, cases, "code", {**fixture, "created_by": "seed"})
        _backfill_versions(db)
        return {table.name: db.scalar(select(func.count()).select_from(table))
                for table in (users, cases, case_versions)}


if __name__ == "__main__":
    setup_schema()
    print(json.dumps(seed(), sort_keys=True))
