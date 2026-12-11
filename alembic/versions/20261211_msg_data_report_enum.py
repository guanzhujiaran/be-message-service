"""为互动枚举列追加 DATA_REPORT（2.73.0 数据报告）。

数据报告是新增的业务资源类型（`InteractionBizTypeEnum.DATA_REPORT = 17`，
对外文字 ``data_report``）。be-message 里所有 `bizType` / 评论区 `type` 列都是
`sa.Enum(InteractionBizTypeEnum)`，在 MySQL 落成**原生 ENUM（存成员名）**；
新增成员必须同步 ALTER 这些列，否则点赞 / 收藏 / 评论写入会因
``Data truncated for column`` 失败。

做法与 2.61.0 的 `others_lot_dyn` 一致：按 `information_schema` 现有定义幂等追加，
不假设成员顺序（生产库存在两种历史尾序）。只处理同时包含 ``DYNAMIC`` 与 ``LOTTERY``
的枚举列 —— 这组取值是 `InteractionBizTypeEnum` 的稳定指纹，避免误伤其它枚举。

Revision ID: 20261211_msg_data_report_enum
Revises: 20261209_msg_user_feedback
Create Date: 2026-12-11 13:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261211_msg_data_report_enum"
down_revision: str | Sequence[str] | None = "20261209_msg_user_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_MEMBER = "DATA_REPORT"

_FIND_COLUMNS = sa.text(
    """
    SELECT TABLE_NAME   AS table_name,
           COLUMN_NAME  AS column_name,
           COLUMN_TYPE  AS column_type,
           IS_NULLABLE  AS is_nullable,
           COLUMN_DEFAULT AS column_default,
           COLUMN_COMMENT AS column_comment
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND DATA_TYPE = 'enum'
       AND COLUMN_TYPE LIKE '%''DYNAMIC''%'
       AND COLUMN_TYPE LIKE '%''LOTTERY''%'
    """
)


def _sql_str(value: object) -> str:
    """字符串字面量（转义反斜杠与单引号）。"""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _alter_columns(add: bool) -> None:
    bind = op.get_bind()
    rows = bind.execute(_FIND_COLUMNS).mappings().all()
    for row in rows:
        column_type = str(row["column_type"])
        has_member = f"'{_NEW_MEMBER}'" in column_type
        if add and has_member:
            continue
        if not add and not has_member:
            continue

        if add:
            new_type = column_type[:-1] + f",'{_NEW_MEMBER}')"
        else:
            values = column_type[len("enum(") : -1]
            kept = [
                v
                for v in values.split(",")
                if v.strip().strip("'").upper() != _NEW_MEMBER
            ]
            new_type = "enum(" + ",".join(kept) + ")"

        nullable = "NULL" if row["is_nullable"] == "YES" else "NOT NULL"
        default = (
            ""
            if row["column_default"] is None
            else f" DEFAULT {_sql_str(row['column_default'])}"
        )
        comment = (
            ""
            if not row["column_comment"]
            else f" COMMENT {_sql_str(row['column_comment'])}"
        )
        bind.execute(
            sa.text(
                f"ALTER TABLE `{row['table_name']}` "
                f"MODIFY COLUMN `{row['column_name']}` {new_type} "
                f"{nullable}{default}{comment}"
            )
        )


def upgrade() -> None:
    """给所有互动枚举列追加 DATA_REPORT（幂等）。"""
    _alter_columns(add=True)


def downgrade() -> None:
    """移除 DATA_REPORT 成员（幂等；仅当列里没有该成员时跳过）。"""
    _alter_columns(add=False)
