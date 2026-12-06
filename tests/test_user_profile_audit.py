"""用户资料（昵称 / 个性签名）审核集成测试（2.72.0，先发后审）。

覆盖：
- 变更即落 `NORMAL` 单据 + CREATE 流水（审核起点 = 已通过）；
- 管理端驳回 / 下架：状态迁移 + REJECT/HIDE 流水 + pptr 公开字段回滚旧值；
- 恢复：回到 `NORMAL` + 新值写回 pptr；
- 被处置后用户再改内容：APPROVE 流水 + 回到 `NORMAL`；
- 非法流转（已下架再驳回）抛 `StateTransitionError`；
- 列表 / 统计口径。

pptr 写回默认用桩替换（只断言目标值），另有单独用例验证真实写库效果。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import col, select, text
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

from app.core import database as db_mod
from app.core.config import settings
from app.core.database import new_pptr_session, new_session
from app.models.db import TResourceAuditLog, TUserProfileAudit
from app.models.enums import (
    MomentAuditLogActionEnum,
    ResourceAuditStatusEnum,
    UserProfileFieldEnum,
)
from app.models.pptr_db import PptrUserDetail, PptrUserInfo
from app.services.moderation.resources import UserProfileAuditMachine
from app.services.moderation.state_machine import (
    ModerationAction,
    StateTransitionError,
)
from app.services.user.profile_audit import UserProfileAuditService

MID = 944001
MID_PPTR = 944002

_S = ResourceAuditStatusEnum


@pytest.fixture(autouse=True)
async def _bind_engines():
    """重建 MySQL / pptr 两个 engine（避免跨事件循环复用），并预清理本模块数据。"""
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

    pptr_engine = create_async_engine(
        url=settings.postgres_pptr_url, pool_pre_ping=True, future=True
    )
    db_mod.pptr_engine = pptr_engine
    db_mod.pptr_session_maker = async_sessionmaker(
        bind=pptr_engine,
        class_=SQLModelAsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    await _cleanup()
    yield
    await _cleanup()
    await engine.dispose()
    await pptr_engine.dispose()


async def _cleanup() -> None:
    async with new_session() as s:
        await s.exec(
            text(
                "DELETE FROM TResourceAuditLog WHERE bizType = 'USER_PROFILE' "
                "AND bizId IN (SELECT pk FROM TUserProfileAudit "
                f"WHERE mid IN ({MID}, {MID_PPTR}))"
            )
        )
        await s.exec(
            text(f"DELETE FROM TUserProfileAudit WHERE mid IN ({MID}, {MID_PPTR})")
        )
        await s.commit()
    async with new_pptr_session() as p:
        await p.exec(text(f'DELETE FROM "TUserDetail" WHERE mid = {MID_PPTR}'))
        await p.exec(text(f'DELETE FROM "TUserInfo" WHERE uid = {MID_PPTR}'))
        await p.commit()


async def _logs(pk: int) -> list[TResourceAuditLog]:
    async with new_session() as s:
        return list(
            (
                await s.exec(
                    select(TResourceAuditLog)
                    .where(
                        col(TResourceAuditLog.bizType) == UserProfileAuditMachine.biz_type,
                        col(TResourceAuditLog.bizId) == pk,
                    )
                    .order_by(col(TResourceAuditLog.pk))
                )
            ).all()
        )


async def _row(pk: int) -> TUserProfileAudit:
    async with new_session() as s:
        row = await s.get(TUserProfileAudit, pk)
        assert row is not None
        return row


async def test_record_change_creates_normal_row_and_create_log():
    """改昵称：落 NORMAL 单据 + CREATE 流水（审核起点是「已通过」）。"""
    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s,
            mid=MID,
            uname="新昵称",
            prev_uname="旧昵称",
        )
        await s.commit()

    async with new_session() as s:
        row = (
            await s.exec(
                select(TUserProfileAudit).where(
                    col(TUserProfileAudit.mid) == MID,
                    col(TUserProfileAudit.field) == UserProfileFieldEnum.UNAME,
                )
            )
        ).one()

    assert row.auditStatus is _S.NORMAL
    assert row.value == "新昵称"
    assert row.fallbackValue == "旧昵称"

    logs = await _logs(int(row.pk))
    assert len(logs) == 1
    assert logs[0].actionType is MomentAuditLogActionEnum.CREATE
    assert logs[0].fromStatus is None
    assert logs[0].toStatus is _S.NORMAL


async def test_reject_rollbacks_to_fallback_and_writes_log(monkeypatch):
    """驳回：状态 REJECTED + REJECT 流水 + pptr 回滚到变更前值。"""
    written: list[tuple] = []

    async def _fake_write(mid, field, value):
        written.append((mid, field, value))
        return True

    monkeypatch.setattr(
        UserProfileAuditService, "_write_public_field", staticmethod(_fake_write)
    )

    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="违规昵称", prev_uname="干净昵称"
        )
        await s.commit()
        row = (
            await s.exec(
                select(TUserProfileAudit).where(col(TUserProfileAudit.mid) == MID)
            )
        ).one()
        pk = int(row.pk)

    async with new_session() as s:
        item = await UserProfileAuditService.reject(
            s, pk, operator_mid=9999, reason="昵称含违规词"
        )

    assert item.auditStatus == _S.REJECTED.name
    assert written == [(MID, UserProfileFieldEnum.UNAME, "干净昵称")]

    logs = await _logs(pk)
    assert [log.actionType for log in logs] == [
        MomentAuditLogActionEnum.CREATE,
        MomentAuditLogActionEnum.REJECT,
    ]
    assert logs[-1].toStatus is _S.REJECTED
    assert logs[-1].rejectReason == "昵称含违规词"
    assert logs[-1].mid == 9999


async def test_approve_restores_value(monkeypatch):
    """恢复：回到 NORMAL + APPROVE 流水 + 新值写回 pptr。"""
    written: list[tuple] = []

    async def _fake_write(mid, field, value):
        written.append((mid, field, value))
        return True

    monkeypatch.setattr(
        UserProfileAuditService, "_write_public_field", staticmethod(_fake_write)
    )

    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, sign="个性签名", prev_sign="旧签名"
        )
        await s.commit()
        row = (
            await s.exec(
                select(TUserProfileAudit).where(
                    col(TUserProfileAudit.mid) == MID,
                    col(TUserProfileAudit.field) == UserProfileFieldEnum.SIGN,
                )
            )
        ).one()
        pk = int(row.pk)

    async with new_session() as s:
        await UserProfileAuditService.reject(
            s, pk, operator_mid=9999, reason="误判"
        )
    written.clear()

    async with new_session() as s:
        item = await UserProfileAuditService.approve(
            s, pk, operator_mid=9999, remark="复核通过"
        )

    assert item.auditStatus == _S.NORMAL.name
    assert written == [(MID, UserProfileFieldEnum.SIGN, "个性签名")]
    actions = [log.actionType for log in await _logs(pk)]
    assert actions == [
        MomentAuditLogActionEnum.CREATE,
        MomentAuditLogActionEnum.REJECT,
        MomentAuditLogActionEnum.APPROVE,
    ]


async def test_resubmit_after_reject_returns_to_normal():
    """被驳回后又改新内容：经 APPROVE 回到 NORMAL（新内容已过同步文本审核）。"""
    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="第一次", prev_uname="原名"
        )
        await s.commit()
        row = (
            await s.exec(
                select(TUserProfileAudit).where(col(TUserProfileAudit.mid) == MID)
            )
        ).one()
        pk = int(row.pk)

    async with new_session() as s:
        await UserProfileAuditMachine.run(
            s, await s.get(TUserProfileAudit, pk), action=ModerationAction.REJECT,
            actor_mid=9999, reason="违规",
        )
        await s.commit()

    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="第二次改名", prev_uname="第一次"
        )
        await s.commit()

    row = await _row(pk)
    assert row.auditStatus is _S.NORMAL
    assert row.value == "第二次改名"

    actions = [log.actionType for log in await _logs(pk)]
    assert actions == [
        MomentAuditLogActionEnum.CREATE,
        MomentAuditLogActionEnum.REJECT,
        MomentAuditLogActionEnum.APPROVE,
    ]


async def test_identical_value_does_not_touch_row():
    """提交与当前值相同：不产生 / 不更新单据（避免无意义流水）。"""
    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="同名", prev_uname="同名"
        )
        await s.commit()

    async with new_session() as s:
        rows = (
            await s.exec(
                select(TUserProfileAudit).where(col(TUserProfileAudit.mid) == MID)
            )
        ).all()
    assert rows == []


async def test_illegal_transition_raises():
    """已下架的单据不能再驳回（迁移表唯一拦截点）。"""
    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="某昵称", prev_uname="原名"
        )
        await s.commit()
        row = (
            await s.exec(
                select(TUserProfileAudit).where(col(TUserProfileAudit.mid) == MID)
            )
        ).one()
        pk = int(row.pk)

    async with new_session() as s:
        await UserProfileAuditMachine.run(
            s, await s.get(TUserProfileAudit, pk), action=ModerationAction.HIDE,
            actor_mid=9999,
        )
        await s.commit()

    async with new_session() as s:
        with pytest.raises(StateTransitionError):
            await UserProfileAuditMachine.run(
                s,
                await s.get(TUserProfileAudit, pk),
                action=ModerationAction.REJECT,
                actor_mid=9999,
                reason="x",
            )


async def test_list_and_statistics():
    """列表按更新时间倒序返回；统计按状态聚合。"""
    async with new_session() as s:
        await UserProfileAuditService.record_change(
            s, mid=MID, uname="昵称A", prev_uname=None
        )
        await UserProfileAuditService.record_change(
            s, mid=MID, sign="签名A", prev_sign=None
        )
        await s.commit()

    async with new_session() as s:
        resp = await UserProfileAuditService.list_queue(
            s, audit_status=_S.NORMAL, page_num=1, page_size=10
        )
        stats = await UserProfileAuditService.statistics(s)

    assert resp.total == 2
    assert {i.field for i in resp.items} == {"uname", "sign"}
    assert all(i.midStr == str(MID) for i in resp.items)
    assert stats.total == 2
    assert stats.byStatus.get("normal") == 2


async def test_write_public_field_real_pptr():
    """真实写 pptr：回滚覆盖 / 清空都能落到 TUserDetail。"""
    async with new_pptr_session() as p:
        p.add(PptrUserInfo(uid=MID_PPTR, user_name=f"u{MID_PPTR}", role="level0"))
        await p.flush()
        p.add(
            PptrUserDetail(
                mid=MID_PPTR, uname=f"nick{MID_PPTR}", sign="old sign"
            )
        )
        await p.commit()

    ok = await UserProfileAuditService._write_public_field(
        MID_PPTR, UserProfileFieldEnum.SIGN, ""
    )
    assert ok is True

    async with new_pptr_session() as p:
        d = (
            await p.exec(
                select(PptrUserDetail).where(col(PptrUserDetail.mid) == MID_PPTR)
            )
        ).one()
    assert d.sign is None

    ok = await UserProfileAuditService._write_public_field(
        MID_PPTR, UserProfileFieldEnum.SIGN, "restored sign"
    )
    assert ok is True
    async with new_pptr_session() as p:
        d = (
            await p.exec(
                select(PptrUserDetail).where(col(PptrUserDetail.mid) == MID_PPTR)
            )
        ).one()
    assert d.sign == "restored sign"
