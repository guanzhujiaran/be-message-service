"""用户资料（昵称 / 个性签名）审核的请求 / 响应模型（2.72.0）。

与头像 / 封面的「先审后发」不同，资料是**先发后审**：单据以 `NORMAL`（已通过）
为起点，管理端只做事后处置（驳回 / 下架）与恢复。

对外时间统一为**秒级 int32 时间戳**（见项目 unix-timestamp 规则）。
"""

from sqlmodel import Field, SQLModel

from app.models.schemas.base import auto_str


@auto_str
class UserProfileAuditItem(SQLModel):
    """管理端资料审核队列中的单条单据（含作者昵称，来自 pptr 回查）。"""

    pk: int = Field(description="审核单据主键（= bizId）")
    midStr: str = Field(description="资料所属用户 UID（字符串，避免前端精度丢失）")
    field: str = Field(description="字段：uname（昵称）/ sign（个性签名）")
    fieldLabel: str = Field(description="字段中文名（昵称 / 个性签名）")
    value: str | None = Field(default=None, description="当前生效值")
    fallbackValue: str | None = Field(
        default=None, description="变更前值（处置时回滚到它）"
    )
    authorName: str | None = Field(default=None, description="用户昵称（pptr 回查）")
    authorAvatar: str | None = Field(default=None, description="用户头像（pptr 回查）")
    auditStatus: str = Field(
        description="审核状态（统一枚举 .name）：NORMAL=已通过 / REJECTED=已驳回 / HIDDEN=已下架"
    )
    auditReason: str | None = Field(default=None, description="最近一次处置原因")
    auditOperatorMidStr: str | None = Field(
        default=None, description="处置人 UID（字符串，可空）"
    )
    auditedAt: int | None = Field(default=None, description="处置时间（秒级时间戳）")
    createdAt: int | None = Field(default=None, description="创建时间（秒级时间戳）")


@auto_str
class UserProfileAuditListResp(SQLModel):
    """管理端资料审核列表响应。"""

    items: list[UserProfileAuditItem] = Field(default_factory=list)
    total: int = Field(default=0, description="符合条件的总数")
    page_num: int = Field(default=1)
    page_size: int = Field(default=20)


__all__ = [
    "UserProfileAuditItem",
    "UserProfileAuditListResp",
]
