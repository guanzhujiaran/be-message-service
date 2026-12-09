"""新增全站统一用户反馈表 ``TUserFeedback``。

2.73.0：反馈从 RPA-Browser 迁移到 be-message 统一管理。所有反馈入口
（首页 / 抽奖数据页「反馈bug」、RPA「反馈问题」、MCP 上报等）统一落本表，
管理端由 ``/api/v1/message/feedback/admin/*`` 提供 CRUD。

结构严格对齐 ``app/models/db/feedback_tbl.py`` + ``bili_common.models.db.BaseTimestamp``：

- ``created_at`` 带索引（``BaseTimestamp.index=True``）；
- ``report_id`` 唯一索引（uuid hex）；
- ``mid`` / ``status`` 普通索引（管理端筛选）；
- ``description`` / ``context`` / ``admin_remark`` 为 TEXT。

升级/降级都先探测表是否存在，保证在「dev 已手工建表、生产缺表」两种库上可重复执行。

Revision ID: 20261209_msg_user_feedback
Revises: 20261207_msg_user_profile_audit
Create Date: 2026-12-09 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from sqlalchemy import inspect

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261209_msg_user_feedback"
down_revision: str | Sequence[str] | None = "20261207_msg_user_profile_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "TUserFeedback"


def _table_exists() -> bool:
    """探测目标表是否已存在（dev 已手工建表 / 生产缺表都要能跑）。"""
    return _TABLE_NAME in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    """Upgrade schema：建 TUserFeedback；已存在则跳过（幂等）。"""
    if _table_exists():
        return

    op.create_table(
        _TABLE_NAME,
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sa.BIGINT(), autoincrement=True, nullable=False),
        sa.Column(
            "report_id",
            sqlmodel.sql.sqltypes.AutoString(length=64),
            nullable=False,
        ),
        sa.Column("mid", sa.BIGINT(), nullable=True),
        sa.Column(
            "uname", sqlmodel.sql.sqltypes.AutoString(length=128), nullable=True
        ),
        sa.Column(
            "contact", sqlmodel.sql.sqltypes.AutoString(length=256), nullable=True
        ),
        sa.Column(
            "category",
            sqlmodel.sql.sqltypes.AutoString(length=32),
            nullable=False,
            server_default="bug",
        ),
        sa.Column(
            "title", sqlmodel.sql.sqltypes.AutoString(length=256), nullable=False
        ),
        sa.Column("description", sa.Text(), nullable=False),
        # MySQL 不允许 TEXT 列带默认值：由 ORM 侧 default="" 保证写入
        sa.Column("context", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sqlmodel.sql.sqltypes.AutoString(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("admin_remark", sa.Text(), nullable=False),
        sa.Column("handled_by", sa.BIGINT(), nullable=True),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        comment="用户反馈表（全站统一：用户端提交 + 管理端 CRUD）",
    )
    op.create_index(
        op.f("ix_TUserFeedback_created_at"),
        _TABLE_NAME,
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_TUserFeedback_report_id"),
        _TABLE_NAME,
        ["report_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_TUserFeedback_mid"),
        _TABLE_NAME,
        ["mid"],
        unique=False,
    )
    op.create_index(
        op.f("ix_TUserFeedback_status"),
        _TABLE_NAME,
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema：删表；不存在则跳过（与 upgrade 对称）。"""
    if not _table_exists():
        return

    op.drop_index(op.f("ix_TUserFeedback_status"), table_name=_TABLE_NAME)
    op.drop_index(op.f("ix_TUserFeedback_mid"), table_name=_TABLE_NAME)
    op.drop_index(op.f("ix_TUserFeedback_report_id"), table_name=_TABLE_NAME)
    op.drop_index(op.f("ix_TUserFeedback_created_at"), table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
