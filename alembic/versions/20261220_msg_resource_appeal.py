"""新增资源申诉表 ``TResourceAppeal``（D 组申诉闭环）。

- 唯一索引 ``uk_resource_appeal_open``：待审 `openFlag=1` 时同一
  (bizType,bizId,mid) 只能一条；结案置 NULL（MySQL 唯一索引允许多 NULL）。
- 枚举列按 SQLAlchemy SAEnum 落**成员名**（与既有表一致），不用原生 MySQL ENUM。
- 升级/降级先探测表是否存在，dev 已建表 / 生产缺表都能重复执行。

Revision ID: 20261220_msg_resource_appeal
Revises: 20261211_msg_data_report_enum
Create Date: 2026-12-20 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from sqlalchemy import inspect

from alembic import op

revision: str = "20261220_msg_resource_appeal"
down_revision: str | Sequence[str] | None = "20261211_msg_data_report_enum"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "TResourceAppeal"

_BIZ_TYPES = [
    "DYNAMIC", "LOTTERY", "RPA_ACTION", "RPA_WORKFLOW", "RPA_BROWSER", "RPA_PLUGIN",
    "COMMENT", "USER", "TOPIC", "DM", "AVATAR", "FOLDER_COVER", "REPORT", "RPA_TAG",
    "OTHERS_LOT_DYN", "USER_PROFILE", "DATA_REPORT",
]


def _table_exists() -> bool:
    return _TABLE_NAME in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _table_exists():
        return
    op.create_table(
        _TABLE_NAME,
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sa.BIGINT(), autoincrement=True, nullable=False),
        sa.Column(
            "bizType",
            sa.Enum(*_BIZ_TYPES, name="interactionbiztypeenum"),
            nullable=False,
        ),
        sa.Column("bizId", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column("mid", sa.BIGINT(), nullable=False),
        sa.Column("reason", sqlmodel.sql.sqltypes.AutoString(length=500), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "APPROVED", "REJECTED", name="appealstatusenum"),
            nullable=False,
            server_default="PENDING",
        ),
        sa.Column("reviewerMid", sa.BIGINT(), nullable=True),
        sa.Column("reviewRemark", sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column("reviewedAt", sa.DateTime(), nullable=True),
        sa.Column("openFlag", sa.Integer(), nullable=True, server_default="1"),
        sa.PrimaryKeyConstraint("id", name="TResourceAppeal_pkey"),
        mysql_charset="utf8mb4",
    )
    op.create_index(
        "uk_resource_appeal_open",
        _TABLE_NAME,
        ["bizType", "bizId", "mid", "openFlag"],
        unique=True,
    )
    op.create_index(
        "idx_resource_appeal_status", _TABLE_NAME, ["status", "created_at"]
    )


def downgrade() -> None:
    if not _table_exists():
        return
    op.drop_index("idx_resource_appeal_status", table_name=_TABLE_NAME)
    op.drop_index("uk_resource_appeal_open", table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
