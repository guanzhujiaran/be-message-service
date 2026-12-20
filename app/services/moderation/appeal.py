"""资源申诉闭环（D 组）。

提交 / 列表 / 审核的业务逻辑全部收敛在此：
- 只有资源**当前处于 REJECTED / HIDDEN** 且申诉人是资源归属人时才允许提交；
- 同一资源同一用户最多一条 PENDING（DB 唯一索引兜底 + 服务层预检）；
- 审核通过走 `get_biz(...).audit_approve()`（状态机 APPROVE → NORMAL + 统一流水），
  **不直接写资源 auditStatus**；驳回只结案并通知；
- 通知是弱依赖，失败只记日志；审核人不能是申诉人本人。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from bili_common.models import InteractionBizTypeEnum
from loguru import logger
from sqlalchemy import func as sa_func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.db import (
    CommentContent,
    CommentIndex,
    DmMessageIndex,
    TFolderCoverAudit,
    TMoment,
    TMomentTopic,
    TResourceAppeal,
    TUserAvatarAudit,
    TUserProfileAudit,
)
from app.models.enums import (
    AppealStatusEnum,
    AuditNoticeOutcomeEnum,
    ResourceAuditStatusEnum,
)
from app.models.schemas.appeal import (
    AppealItem,
    AppealListResp,
    AppealReviewReq,
    AppealSubmitReq,
)
from app.services.audit.notify import send_audit_result_notice
from app.services.interaction_actions.base_biz import get_biz

# 可申诉的资源类型（无个人作者的 LOTTERY / DATA_REPORT 等不在其中）
APPEALABLE_BIZ_TYPES: frozenset[InteractionBizTypeEnum] = frozenset(
    {
        InteractionBizTypeEnum.DYNAMIC,
        InteractionBizTypeEnum.COMMENT,
        InteractionBizTypeEnum.TOPIC,
        InteractionBizTypeEnum.DM,
        InteractionBizTypeEnum.USER_PROFILE,
        InteractionBizTypeEnum.AVATAR,
        InteractionBizTypeEnum.FOLDER_COVER,
    }
)

_REJECTED_STATES = frozenset(
    {ResourceAuditStatusEnum.REJECTED, ResourceAuditStatusEnum.HIDDEN}
)


@dataclass(frozen=True)
class _ResourceSnapshot:
    """资源归属与审核现状（装配用值对象，不跨函数传裸 dict）。"""

    owner_mid: int
    status: ResourceAuditStatusEnum
    reason: str | None
    summary: str | None


def _clip(value: object, limit: int = 200) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\n", " ").strip()
    return text[:limit] or None


def _as_int(biz_id: str) -> int:
    try:
        return int(biz_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("资源 ID 不合法") from exc


async def _resolve_resource(
    session: AsyncSession, biz_type: InteractionBizTypeEnum, biz_id: str
) -> _ResourceSnapshot:
    """按 bizType 查资源作者 + 当前审核状态（后端校验归属，不信前端）。"""
    raw_id = _as_int(biz_id)

    if biz_type is InteractionBizTypeEnum.DYNAMIC:
        row = (await session.exec(select(TMoment).where(col(TMoment.dynId) == raw_id))).first()
        if row is None:
            raise ValueError("动态不存在")
        return _ResourceSnapshot(
            int(row.mid), row.auditStatus, getattr(row, "auditRejectReason", None),
            _clip(getattr(row, "content", None)),
        )

    if biz_type is InteractionBizTypeEnum.COMMENT:
        row = (await session.exec(select(CommentIndex).where(col(CommentIndex.rpid) == raw_id))).first()
        if row is None:
            raise ValueError("评论不存在")
        content = (
            await session.exec(select(CommentContent).where(col(CommentContent.rpid) == raw_id))
        ).first()
        return _ResourceSnapshot(
            int(row.mid), row.auditStatus, getattr(row, "auditRejectReason", None),
            _clip(content.message if content else None),
        )

    if biz_type is InteractionBizTypeEnum.TOPIC:
        row = (
            await session.exec(select(TMomentTopic).where(col(TMomentTopic.topicId) == raw_id))
        ).first()
        if row is None:
            raise ValueError("话题不存在")
        return _ResourceSnapshot(
            int(row.creatorMid), row.auditStatus, getattr(row, "auditRejectReason", None),
            _clip(row.topicName),
        )

    if biz_type is InteractionBizTypeEnum.DM:
        row = (
            await session.exec(
                select(DmMessageIndex).where(col(DmMessageIndex.msgkey) == raw_id).limit(1)
            )
        ).first()
        if row is None:
            raise ValueError("私信不存在")
        return _ResourceSnapshot(
            int(row.sender_uid), row.auditStatus, None,
            _clip(row.content_preview),
        )

    if biz_type is InteractionBizTypeEnum.USER_PROFILE:
        row = (
            await session.exec(
                select(TUserProfileAudit).where(col(TUserProfileAudit.pk) == raw_id)
            )
        ).first()
        if row is None:
            raise ValueError("资料审核单不存在")
        return _ResourceSnapshot(
            int(row.mid), row.auditStatus, getattr(row, "auditReason", None),
            _clip(row.value),
        )

    if biz_type is InteractionBizTypeEnum.AVATAR:
        row = (
            await session.exec(select(TUserAvatarAudit).where(col(TUserAvatarAudit.pk) == raw_id))
        ).first()
        if row is None:
            raise ValueError("头像审核单不存在")
        return _ResourceSnapshot(
            int(row.mid), row.auditStatus, getattr(row, "auditReason", None),
            _clip(row.newAvatar),
        )

    if biz_type is InteractionBizTypeEnum.FOLDER_COVER:
        row = (
            await session.exec(
                select(TFolderCoverAudit).where(col(TFolderCoverAudit.pk) == raw_id)
            )
        ).first()
        if row is None:
            raise ValueError("封面审核单不存在")
        return _ResourceSnapshot(
            int(row.mid), row.auditStatus, getattr(row, "auditReason", None),
            _clip(row.newCover),
        )

    raise ValueError("该资源类型不支持申诉")


def _to_item(row: TResourceAppeal, snapshot: _ResourceSnapshot | None = None) -> AppealItem:
    return AppealItem(
        id=row.id or 0,
        bizType=row.bizType,
        bizId=str(row.bizId),
        mid=row.mid,
        reason=row.reason,
        status=row.status,
        reviewerMid=row.reviewerMid,
        reviewRemark=row.reviewRemark,
        createdAt=int(row.created_at.timestamp()) if row.created_at else 0,
        reviewedAt=int(row.reviewedAt.timestamp()) if row.reviewedAt else None,
        originalReason=snapshot.reason if snapshot else None,
        resourceSummary=snapshot.summary if snapshot else None,
    )


async def _items_with_snapshot(
    session: AsyncSession, rows: list[TResourceAppeal]
) -> list[AppealItem]:
    """列表装配：逐条查资源摘要 / 原审核原因（最多 50 条，避免隐式 IO 爆炸）。"""
    out: list[AppealItem] = []
    for row in rows:
        try:
            snapshot = await _resolve_resource(session, row.bizType, str(row.bizId))
        except Exception as exc:  # 资源已删除也要能展示申诉单
            logger.debug(f"申诉资源摘要回捞失败 appeal={row.id}: {exc}")
            snapshot = None
        out.append(_to_item(row, snapshot))
    return out


async def submit(session: AsyncSession, *, mid: int, req: AppealSubmitReq) -> AppealItem:
    """提交申诉：归属 + 状态 + 待审唯一校验。"""
    if req.bizType not in APPEALABLE_BIZ_TYPES:
        raise ValueError("该资源类型不支持申诉")
    snapshot = await _resolve_resource(session, req.bizType, req.bizId)
    if snapshot.owner_mid != int(mid):
        raise ValueError("只能申诉自己的内容")
    if snapshot.status not in _REJECTED_STATES:
        raise ValueError("仅被驳回或下架的内容可以申诉")

    dup = (
        await session.exec(
            select(TResourceAppeal)
            .where(col(TResourceAppeal.bizType) == req.bizType)
            .where(col(TResourceAppeal.bizId) == str(req.bizId))
            .where(col(TResourceAppeal.mid) == int(mid))
            .where(col(TResourceAppeal.status) == AppealStatusEnum.PENDING)
        )
    ).first()
    if dup is not None:
        raise ValueError("已有待审申诉")

    row = TResourceAppeal(
        bizType=req.bizType,
        bizId=str(req.bizId),
        mid=int(mid),
        reason=req.reason,
        status=AppealStatusEnum.PENDING,
        openFlag=1,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _to_item(row, snapshot)


async def list_mine(
    session: AsyncSession,
    *,
    mid: int,
    status: AppealStatusEnum | None = None,
    offset: int = 0,
    limit: int = 10,
) -> AppealListResp:
    """用户只看自己的申诉单。"""
    stmt = select(TResourceAppeal).where(col(TResourceAppeal.mid) == int(mid))
    if status is not None:
        stmt = stmt.where(col(TResourceAppeal.status) == status)
    total = (
        await session.exec(select(sa_func.count()).select_from(stmt.subquery()))
    ).one()
    rows = (
        await session.exec(
            stmt.order_by(col(TResourceAppeal.created_at).desc()).offset(offset).limit(limit)
        )
    ).all()
    return AppealListResp(items=await _items_with_snapshot(session, list(rows)), total=int(total))


async def list_admin(
    session: AsyncSession,
    *,
    status: AppealStatusEnum | None = None,
    biz_type: InteractionBizTypeEnum | None = None,
    start_ts: int | None = None,
    end_ts: int | None = None,
    offset: int = 0,
    limit: int = 10,
) -> AppealListResp:
    """管理员看全部申诉单，可按状态 / 类型 / 时间筛选。"""
    stmt = select(TResourceAppeal)
    if status is not None:
        stmt = stmt.where(col(TResourceAppeal.status) == status)
    if biz_type is not None:
        stmt = stmt.where(col(TResourceAppeal.bizType) == biz_type)
    if start_ts:
        stmt = stmt.where(col(TResourceAppeal.created_at) >= datetime.fromtimestamp(start_ts))
    if end_ts:
        stmt = stmt.where(col(TResourceAppeal.created_at) <= datetime.fromtimestamp(end_ts))
    total = (
        await session.exec(select(sa_func.count()).select_from(stmt.subquery()))
    ).one()
    rows = (
        await session.exec(
            stmt.order_by(col(TResourceAppeal.created_at).desc()).offset(offset).limit(limit)
        )
    ).all()
    return AppealListResp(items=await _items_with_snapshot(session, list(rows)), total=int(total))


async def review(
    session: AsyncSession, *, reviewer_mid: int, req: AppealReviewReq
) -> AppealItem:
    """RootUser 审核申诉；重复审核幂等返回已结案单据。"""
    row = (
        await session.exec(select(TResourceAppeal).where(col(TResourceAppeal.id) == req.appealId))
    ).first()
    if row is None:
        raise ValueError("申诉单不存在")
    if row.status != AppealStatusEnum.PENDING:
        return _to_item(row)
    if int(reviewer_mid) == int(row.mid):
        raise ValueError("审核人不能是申诉人本人")
    if not req.approve and not req.remark:
        raise ValueError("驳回申诉必须填写原因")

    snapshot = await _resolve_resource(session, row.bizType, str(row.bizId))
    if req.approve:
        # 资源可能已被其它管理动作恢复：幂等结案，不重复触发状态迁移
        if snapshot.status not in _REJECTED_STATES:
            logger.info(f"申诉资源已恢复，幂等结案 appeal={row.id}")
        else:
            biz = get_biz(row.bizType, session, str(row.bizId), reviewer_mid)
            await biz.audit_approve(remark=req.remark)

    row.status = (
        AppealStatusEnum.APPROVED if req.approve else AppealStatusEnum.REJECTED
    )
    row.reviewerMid = int(reviewer_mid)
    row.reviewRemark = req.remark
    row.reviewedAt = datetime.now()
    row.openFlag = None
    await session.commit()
    await session.refresh(row)

    try:
        await send_audit_result_notice(
            int(row.mid),
            subject_label="申诉",
            resource_id=row.id or 0,
            outcome=(
                AuditNoticeOutcomeEnum.APPROVED
                if req.approve
                else AuditNoticeOutcomeEnum.REJECTED
            ),
            reason=req.remark,
        )
    except Exception as exc:
        logger.warning(f"申诉结果通知投递失败（弱依赖，已忽略）: {exc}")

    return _to_item(row, snapshot)


__all__ = ["APPEALABLE_BIZ_TYPES", "list_admin", "list_mine", "review", "submit"]
