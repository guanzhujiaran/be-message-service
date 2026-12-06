"""用户资料（昵称 / 个性签名）审核表 ORM 模型（be-message MySQL 主库）。

与头像 / 封面的「先审后发」不同，资料类字段是**先发后审**：

- 用户修改昵称 / 签名 → pptr `TUserDetail` 即时生效（写入前仍有同步文本审核
  拦截高危词），同时在本表 upsert 一条 `auditStatus=normal` 单据，作为**审核起点**；
- 管理端事后认为违规 → `rejected`（驳回）/ `hidden`（下架），并回滚 pptr 公开字段
  到 `fallbackValue`（变更前的旧值）；
- 恢复 → `normal`，把 `value` 写回 pptr；
- 被处置后又改了新内容 → 新值通过同步审核即回到 `normal`（历史靠
  `TResourceAuditLog` 流水追溯）。

约束（对齐 `app.models.db` 既有规范）：
- 表名沿用 `"T"` 前缀 PascalCase（`TUserProfileAudit`）；
- 列名使用 camelCase，Python 属性名与数据库列名完全一致；
- 时间戳用 `TimestampMixin`；
- `mid` 仅存 BIGINT，不建跨库外键（用户主数据在 pptr Postgres）；
- `(mid, field)` 唯一：同一用户每个字段只保留**当前生效**的那张单据。
"""

from pydantic import NaiveDatetime
from sqlalchemy import BIGINT, Index, PrimaryKeyConstraint, UniqueConstraint, text
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field

from app.models.db.base_tbl import TimestampMixin
from app.models.enums import ResourceAuditStatusEnum, UserProfileFieldEnum


class TUserProfileAudit(TimestampMixin, table=True):
    """用户资料审核单据（`(mid, field)` 唯一，先发后审，起点 `normal`）。"""

    __tablename__ = "TUserProfileAudit"
    __table_args__ = (
        PrimaryKeyConstraint("pk", name="TUserProfileAudit_pkey"),
        UniqueConstraint("mid", "field", name="uq_user_profile_audit_mid_field"),
        Index(
            "idx_user_profile_audit_status_created",
            "auditStatus",
            text("created_at DESC"),
        ),
        {
            "extend_existing": True,
            "comment": "用户资料（昵称/签名）审核单：先发后审，处置时回滚 pptr 公开字段",
        },
    )

    pk: int = Field(
        default=None,
        primary_key=True,
        sa_type=BIGINT,
        sa_column_kwargs={"autoincrement": True},
    )
    mid: int = Field(
        default=None,
        nullable=False,
        sa_type=BIGINT,
        description="资料所属用户 UID（不建跨库 FK，用户主数据在 pptr Postgres）",
    )
    field: UserProfileFieldEnum = Field(
        default=None,
        nullable=False,
        sa_type=SAEnum(UserProfileFieldEnum),
        description="字段：uname（昵称）/ sign（个性签名）",
    )
    value: str | None = Field(
        default=None,
        max_length=1024,
        description="当前生效值（用户最近一次通过文本审核提交的内容）",
    )
    fallbackValue: str | None = Field(
        default=None,
        max_length=1024,
        description="变更前值（处置时回滚到它；为空表示回滚为空值）",
    )
    auditStatus: ResourceAuditStatusEnum = Field(
        default=ResourceAuditStatusEnum.NORMAL,
        nullable=False,
        sa_type=SAEnum(ResourceAuditStatusEnum),
        description="审核状态：normal（已通过，起点）/rejected（驳回）/hidden（下架）",
    )
    auditOperatorMid: int | None = Field(
        default=None, sa_type=BIGINT, description="处置人 MID（admin）"
    )
    auditReason: str | None = Field(
        default=None, max_length=500, description="驳回 / 下架原因（处置时填写）"
    )
    auditedAt: NaiveDatetime | None = Field(default=None, description="处置时间")


__all__ = ["TUserProfileAudit"]
