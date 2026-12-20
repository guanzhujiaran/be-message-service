"""资源申诉 API 契约（D 组申诉闭环）。

统一约定：HTTP 200 + body.code；雪花 ID 出参由 `@auto_str` 派生 `*Str`；
时间出参统一秒级 int（见项目 unix-timestamp 规范）。
"""

from __future__ import annotations

from datetime import datetime

from bili_common.models import InteractionBizTypeEnum
from pydantic import field_validator
from sqlmodel import SQLModel

from app.models.enums import AppealStatusEnum
from app.models.schemas.base import auto_str


def _to_seconds(value: datetime | None) -> int | None:
    if value is None:
        return None
    return int(value.timestamp())


@auto_str
class AppealSubmitReq(SQLModel):
    bizType: InteractionBizTypeEnum
    bizId: str
    reason: str

    @field_validator("reason")
    @classmethod
    def _check_reason(cls, v: str) -> str:
        v = (v or "").strip()
        if not (1 <= len(v) <= 500):
            raise ValueError("申诉理由需为 1~500 字")
        return v

    @field_validator("bizId")
    @classmethod
    def _check_biz_id(cls, v: str) -> str:
        v = str(v or "").strip()
        if not v or len(v) > 64:
            raise ValueError("资源 ID 不合法")
        return v


@auto_str
class AppealReviewReq(SQLModel):
    appealId: int
    approve: bool
    remark: str | None = None

    @field_validator("remark")
    @classmethod
    def _check_remark(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if len(v) > 500:
            raise ValueError("审核备注最多 500 字")
        return v or None


@auto_str
class AppealItem(SQLModel):
    id: int
    bizType: InteractionBizTypeEnum
    bizId: str
    mid: int
    reason: str
    status: AppealStatusEnum
    reviewerMid: int | None = None
    reviewRemark: str | None = None
    createdAt: int
    reviewedAt: int | None = None
    #: 原审核驳回原因（从资源当前审核字段读取，不入库冗余）
    originalReason: str | None = None
    #: 资源摘要（动态正文 / 评论内容 / 话题名称等，供管理端审阅）
    resourceSummary: str | None = None


class AppealListResp(SQLModel):
    items: list[AppealItem]
    total: int


__all__ = [
    "AppealItem",
    "AppealListResp",
    "AppealReviewReq",
    "AppealSubmitReq",
]
