"""补齐 TUserProfileAudit 建表迁移（2.72.0 用户资料先发后审）。

生产库缺失本表，导致 ``GET /api/v1/user/profile/audit/list`` 与 ``/statistics``
报 MySQL 1146（Table 'BiliMessageDB.TUserProfileAudit' doesn't exist）。
模型早在 2.72.0 就已落地，但版本链里没有对应迁移；本条把它补上。

结构严格对齐 ``app/models/db/user_profile_audit_tbl.py`` +
``bili_common.models.db.BaseTimestamp``，以及
``docs/be-message-审核状态机OOP重构方案.md`` §阶段三的 DDL：

- ``field`` 用成员名 ``UNAME``/``SIGN``（SQLAlchemy ``sa.Enum`` 落库成员名，
  不是 StrEnum 的 ``uname``/``sign`` 字面值）；
- ``auditStatus`` 用成员名 ``NORMAL``/``AUDITING``/``REJECTED``/``HIDDEN``/``DELETED``，
  服务端默认 ``NORMAL``（与 ORM Python 侧 default 一致）；
- ``created_at`` 带索引（``BaseTimestamp.index=True``）。

升级/降级都先探测表是否存在，保证在「dev 已手工建表、生产缺表」两种库上都可重复执行。

Revision ID: 20261207_msg_user_profile_audit
Revises: 20261013_msg_push_toggles
Create Date: 2026-12-07 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from sqlalchemy import inspect

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261207_msg_user_profile_audit"
down_revision: str | Sequence[str] | None = "20261013_msg_push_toggles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "TUserProfileAudit"


def _table_exists() -> bool:
    """探测目标表是否已存在（dev 已手工建表 / 生产缺表都要能跑）。"""
    return _TABLE_NAME in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    """Upgrade schema：建 TUserProfileAudit；已存在则跳过（幂等）。"""
    if _table_exists():
        return

    op.create_table(
        _TABLE_NAME,
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("pk", sa.BIGINT(), autoincrement=True, nullable=False),
        sa.Column("mid", sa.BIGINT(), nullable=False),
        sa.Column(
            "field",
            sa.Enum("UNAME", "SIGN", name="userprofilefieldenum"),
            nullable=False,
        ),
        sa.Column(
            "value", sqlmodel.sql.sqltypes.AutoString(length=1024), nullable=True
        ),
        sa.Column(
            "fallbackValue",
            sqlmodel.sql.sqltypes.AutoString(length=1024),
            nullable=True,
        ),
        sa.Column(
            "auditStatus",
            sa.Enum(
                "NORMAL",
                "AUDITING",
                "REJECTED",
                "HIDDEN",
                "DELETED",
                name="resourceauditstatusenum",
            ),
            nullable=False,
            server_default="NORMAL",
        ),
        sa.Column("auditOperatorMid", sa.BIGINT(), nullable=True),
        sa.Column(
            "auditReason", sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True
        ),
        sa.Column("auditedAt", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("pk", name="TUserProfileAudit_pkey"),
        sa.UniqueConstraint("mid", "field", name="uq_user_profile_audit_mid_field"),
        comment="用户资料（昵称/签名）审核单：先发后审，处置时回滚 pptr 公开字段",
    )
    op.create_index(
        "idx_user_profile_audit_status_created",
        _TABLE_NAME,
        ["auditStatus", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        op.f("ix_TUserProfileAudit_created_at"),
        _TABLE_NAME,
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema：删表；不存在则跳过（与 upgrade 对称）。"""
    if not _table_exists():
        return

    op.drop_index(op.f("ix_TUserProfileAudit_created_at"), table_name=_TABLE_NAME)
    op.drop_index("idx_user_profile_audit_status_created", table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
