"""资源申诉闭环（D 组）集成测试。

复用真实 MySQL 主库，独立 mid / dynId 区间。覆盖：
- 仅 REJECTED/HIDDEN 可申诉；归属校验；待审唯一；
- 用户列表 / 管理列表；
- 审核通过走状态机恢复 NORMAL + 流水；重复审核幂等；
- 审核驳回只结案、资源状态不变。
"""

from __future__ import annotations

from datetime import datetime

import pytest
from bili_common.models import InteractionBizTypeEnum
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import select, text
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

from app.core import database as db_mod
from app.core.config import settings
from app.core.database import new_session
from app.models.db import TMoment, TResourceAuditLog
from app.models.enums import (
    AppealStatusEnum,
    MomentTypeEnum,
    ResourceAuditStatusEnum,
)
from app.models.schemas.appeal import AppealReviewReq, AppealSubmitReq
from app.services.moderation.appeal import list_admin, list_mine, review, submit

MID = 944001
ADMIN_MID = 944099
DYN_A = 9440001
DYN_B = 9440002


@pytest.fixture(autouse=True)
async def _bind_engine_per_test():
    engine = create_async_engine(
        settings.mysql_message_url,
        pool_pre_ping=True,
        future=True,
        connect_args={"charset": "utf8mb4", "autocommit": False},
    )
    db_mod.engine = engine
    db_mod.async_session_maker = async_sessionmaker(
        bind=engine,
        class_=SQLModelAsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    await _cleanup()
    yield
    await _cleanup()
    await engine.dispose()


async def _cleanup() -> None:
    async with new_session() as s:
        await s.exec(text(f"DELETE FROM TResourceAppeal WHERE mid = {MID}"))
        await s.exec(
            text(f"DELETE FROM TResourceAuditLog WHERE bizType = 1 AND bizId IN ({DYN_A}, {DYN_B})")
        )
        await s.exec(text(f"DELETE FROM TMoment WHERE dynId IN ({DYN_A}, {DYN_B})"))
        await s.commit()


async def _seed_dynamic(dyn_id: int, status: ResourceAuditStatusEnum) -> None:
    now = datetime.now()
    async with new_session() as s:
        s.add(
            TMoment(
                dynId=dyn_id,
                mid=MID,
                dynType=MomentTypeEnum.WORD,
                contentText="申诉测试动态",
                contentJson=[{"type": "WORDS", "text": "申诉测试动态"}],
                auditStatus=status,
                auditRejectReason="命中审核规则",
                pubTime=now if status is ResourceAuditStatusEnum.NORMAL else None,
                created_at=now,
                updated_at=now,
            )
        )
        await s.commit()


def _req(dyn_id: int) -> AppealSubmitReq:
    return AppealSubmitReq(
        bizType=InteractionBizTypeEnum.DYNAMIC,
        bizId=str(dyn_id),
        reason="内容已修改，申请恢复展示",
    )


async def _dynamic_status(dyn_id: int) -> ResourceAuditStatusEnum:
    async with new_session() as s:
        row = (await s.exec(select(TMoment).where(TMoment.dynId == dyn_id))).first()
        return row.auditStatus


async def test_submit_guard_and_duplicate():
    await _seed_dynamic(DYN_A, ResourceAuditStatusEnum.REJECTED)
    async with new_session() as s:
        item = await submit(s, mid=MID, req=_req(DYN_A))
        assert item.status is AppealStatusEnum.PENDING
        assert item.originalReason == "命中审核规则"
        with pytest.raises(ValueError, match="已有待审申诉"):
            await submit(s, mid=MID, req=_req(DYN_A))
        with pytest.raises(ValueError, match="只能申诉自己的内容"):
            await submit(s, mid=MID + 1, req=_req(DYN_A))

    await _seed_dynamic(DYN_B, ResourceAuditStatusEnum.NORMAL)
    async with new_session() as s:
        with pytest.raises(ValueError, match="仅被驳回或下架"):
            await submit(s, mid=MID, req=_req(DYN_B))


async def test_approve_restores_via_state_machine_and_is_idempotent():
    await _seed_dynamic(DYN_A, ResourceAuditStatusEnum.REJECTED)
    async with new_session() as s:
        item = await submit(s, mid=MID, req=_req(DYN_A))
        mine = await list_mine(s, mid=MID, status=AppealStatusEnum.PENDING)
        admin = await list_admin(s, status=AppealStatusEnum.PENDING)
        assert mine.total >= 1 and admin.total >= 1
        assert any(x.id == item.id for x in mine.items)

        approved = await review(
            s,
            reviewer_mid=ADMIN_MID,
            req=AppealReviewReq(appealId=item.id, approve=True, remark="复核通过"),
        )
        assert approved.status is AppealStatusEnum.APPROVED

    assert await _dynamic_status(DYN_A) is ResourceAuditStatusEnum.NORMAL
    async with new_session() as s:
        logs = (
            await s.exec(
                select(TResourceAuditLog).where(
                    TResourceAuditLog.bizType == InteractionBizTypeEnum.DYNAMIC,
                    TResourceAuditLog.bizId == str(DYN_A),
                )
            )
        ).all()
        assert logs
        # 重复审核幂等：不再触发状态迁移，返回已结案单据
        again = await review(
            s,
            reviewer_mid=ADMIN_MID,
            req=AppealReviewReq(appealId=item.id, approve=True, remark="复核通过"),
        )
        assert again.status is AppealStatusEnum.APPROVED


async def test_reject_closes_appeal_without_changing_resource():
    await _seed_dynamic(DYN_A, ResourceAuditStatusEnum.REJECTED)
    async with new_session() as s:
        item = await submit(s, mid=MID, req=_req(DYN_A))
        with pytest.raises(ValueError, match="审核人不能是申诉人本人"):
            await review(
                s,
                reviewer_mid=MID,
                req=AppealReviewReq(appealId=item.id, approve=False, remark="自审"),
            )
        rejected = await review(
            s,
            reviewer_mid=ADMIN_MID,
            req=AppealReviewReq(appealId=item.id, approve=False, remark="理由不充分"),
        )
        assert rejected.status is AppealStatusEnum.REJECTED

    assert await _dynamic_status(DYN_A) is ResourceAuditStatusEnum.REJECTED
