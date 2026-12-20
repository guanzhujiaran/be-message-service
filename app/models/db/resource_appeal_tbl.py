"""资源申诉单（D 组申诉闭环）。

一条申诉 = 「某用户对某资源的一次待审申诉」。结案后 `openFlag` 置 NULL，
MySQL 唯一索引允许多 NULL，因此同一资源同一用户可再次发起新的申诉，
但同一时刻最多只有一条 PENDING。
"""

from __future__ import annotations

from bili_common.models import InteractionBizTypeEnum
from bili_common.models.db import BaseTimestamp
from pydantic import NaiveDatetime
from sqlalchemy import BIGINT, Index
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, SQLModel

from app.models.enums import AppealStatusEnum

TimestampMixin = BaseTimestamp


class TResourceAppeal(TimestampMixin, SQLModel, table=True):
    __tablename__ = "TResourceAppeal"
    __table_args__ = (
        # 待审唯一：openFlag=1 时同一 (bizType,bizId,mid) 只允许一条；结案置 NULL
        Index(
            "uk_resource_appeal_open",
            "bizType",
            "bizId",
            "mid",
            "openFlag",
            unique=True,
        ),
        Index("idx_resource_appeal_status", "status", "created_at"),
        {"extend_existing": True},
    )

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_type=BIGINT,
        sa_column_kwargs={"autoincrement": True},
        description="申诉单主键（雪花 ID；出参见 AppealItem.idStr）",
    )
    bizType: InteractionBizTypeEnum = Field(
        sa_type=SAEnum(InteractionBizTypeEnum),
        nullable=False,
        description="被申诉资源类型（InteractionBizTypeEnum）",
    )
    bizId: str = Field(
        max_length=64,
        nullable=False,
        description="被申诉资源 ID（统一按字符串存储，兼容雪花 ID）",
    )
    mid: int = Field(sa_type=BIGINT, nullable=False, description="申诉人 UID")
    reason: str = Field(max_length=500, nullable=False, description="申诉理由（≤500 字）")
    status: AppealStatusEnum = Field(
        default=AppealStatusEnum.PENDING,
        sa_type=SAEnum(AppealStatusEnum),
        nullable=False,
        description="申诉状态：PENDING / APPROVED / REJECTED",
    )
    reviewerMid: int | None = Field(
        default=None, sa_type=BIGINT, description="审核人 mid（RootUser）"
    )
    reviewRemark: str | None = Field(
        default=None, max_length=500, description="审核备注 / 驳回原因"
    )
    reviewedAt: NaiveDatetime | None = Field(default=None, description="结案时间")
    openFlag: int | None = Field(
        default=1, description="待审标记：1=待审；结案置 NULL（唯一索引多 NULL 共存）"
    )


__all__ = ["TResourceAppeal"]
