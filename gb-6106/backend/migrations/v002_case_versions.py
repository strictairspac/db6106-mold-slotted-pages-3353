"""版本化变更单与批次版本钉住所引入的表和列。

v001 已存在的库用 ``ALTER TABLE`` 补齐列；新库由 v001 的
``metadata.create_all`` 直接按最新定义建表，因此这里对重复列做容错。
列与索引探测走 SQLAlchemy inspector，MySQL、PostgreSQL 与 SQLite 通用。
"""
from sqlalchemy import inspect, text

from src.models import audit, cases, reviews, runs, users, versions  # Register the tables.
from src.models.base import metadata


def _column_names(connection, table_name):
    return {column["name"] for column in inspect(connection).get_columns(table_name)}


def _index_names(connection, table_name):
    return {index["name"] for index in inspect(connection).get_indexes(table_name)}


def upgrade(connection):
    # 新建 case_versions 表（已存在则跳过）。
    metadata.create_all(connection)

    existing_columns = _column_names(connection, "runs")
    additions = [
        ("version_id", "ALTER TABLE runs ADD COLUMN version_id INTEGER NULL"),
        ("pinned", "ALTER TABLE runs ADD COLUMN pinned INTEGER NOT NULL DEFAULT 1"),
        ("promotion", "ALTER TABLE runs ADD COLUMN promotion VARCHAR(16) NULL"),
    ]
    for column_name, statement in additions:
        if column_name not in existing_columns:
            connection.execute(text(statement))

    if "ix_runs_version_id" not in _index_names(connection, "runs"):
        connection.execute(text("CREATE INDEX ix_runs_version_id ON runs (version_id)"))
