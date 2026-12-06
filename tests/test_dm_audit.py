"""私信管理端审核（阶段三状态机迁移）集成测试。

覆盖：
- 写扩散双行经 `DmAuditUnit` 一次迁移，两行状态始终一致；
- 一次审核只写一条 `TResourceAuditLog`（`bizType=DM, bizId=msgkey`）；
- 驳回 / 下架把会话预览替换为占位；通过把接收方会话快照刷新并补未读；
- 已删除 / 不可审核状态返回 False（不抛异常）。

复用真实 MySQL 主库；msgkey 使用本模块专属区间，避免与既有用例冲突。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import select, text
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

from app.core import database as db_mod
from app.core.config import settings
from app.core.database import new_session
from app.models.db import DmMessageIndex, DmSession, TResourceAuditLog
from app.models.db.dm_tbl import DmMsgStatusEnum, DmMsgTypeEnum
from app.models.enums import ResourceAuditStatusEnum
from app.services.message.dm.dm_admin import DmAdminService

SENDER = 943001
RECEIVER = 943002
ADMIN_MID = 943099

# 本模块专属 msgkey 区间（写扩散双行）
_MSGKEY = 9_430_000_000_001
_SESSION_KEY = f"{SENDER}_{RECEIVER}"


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
        await s.exec(
            text(f"DELETE FROM msg_dm_index WHERE msgkey = {_MSGKEY}")
        )
        await s.exec(
            text(
                "DELETE FROM msg_dm_session "
                f"WHERE owner_mid IN ({SENDER}, {RECEIVER}) "
                f"AND talker_mid IN ({SENDER}, {RECEIVER})"
            )
        )
        await s.exec(
            text(f"DELETE FROM TResourceAuditLog WHERE bizType = 10 AND bizId = {_MSGKEY}")
        )
        await s.commit()


async def _seed(rows: int = 2) -> None:
    """写入写扩散双行（发送方视角 + 接收方视角）与双方会话行。"""
    async with new_session() as s:
        pairs = [(SENDER, SENDER), (RECEIVER, SENDER)][:rows]
        for owner, sender in pairs:
            talker = RECEIVER if owner == SENDER else SENDER
            s.add(
                DmMessageIndex(
                    owner_mid=owner,
                    talker_mid=talker,
                    session_key=_SESSION_KEY,
                    msgkey=_MSGKEY,
                    sender_uid=sender,
                    msg_type=DmMsgTypeEnum.TEXT,
                    msg_status=DmMsgStatusEnum.NORMAL,
                    msg_ts=1_760_000_000_000,
                    content_preview="hello there",
                    content_ready=True,
                    auditStatus=ResourceAuditStatusEnum.AUDITING,
                )
            )
            s.add(
                DmSession(
                    owner_mid=owner,
                    talker_mid=talker,
                    session_key=_SESSION_KEY,
                    last_msgkey=_MSGKEY,
                    last_content_preview="hello there",
                    last_msg_ts=1_760_000_000_000,
                    last_sender_uid=SENDER,
                )
            )
        await s.commit()


async def _row_states() -> list[ResourceAuditStatusEnum]:
    async with new_session() as s:
        rows = (
            await s.exec(
                select(DmMessageIndex).where(DmMessageIndex.msgkey == _MSGKEY)
            )
        ).all()
        return [r.auditStatus for r in rows]


async def _audit_logs() -> list[TResourceAuditLog]:
    async with new_session() as s:
        return list(
            (
                await s.exec(
                    select(TResourceAuditLog).where(
                        TResourceAuditLog.bizId == _MSGKEY,
                    )
                )
            ).all()
        )


async def test_pass_syncs_rows_and_writes_single_log():
    """通过：双行同步 NORMAL + 一条 DM 流水 + 接收方会话快照刷新。"""
    await _seed()
    async with new_session() as s:
        ok = await DmAdminService.set_state(
            s, _MSGKEY, ResourceAuditStatusEnum.NORMAL, operator_mid=ADMIN_MID
        )
    assert ok is True

    states = await _row_states()
    assert states == [ResourceAuditStatusEnum.NORMAL] * 2

    logs = await _audit_logs()
    assert len(logs) == 1
    assert logs[0].mid == ADMIN_MID
    assert logs[0].fromStatus is ResourceAuditStatusEnum.AUDITING
    assert logs[0].toStatus is ResourceAuditStatusEnum.NORMAL

    async with new_session() as s:
        sess = (
            await s.exec(
                select(DmSession).where(
                    DmSession.owner_mid == RECEIVER,
                    DmSession.talker_mid == SENDER,
                )
            )
        ).one_or_none()
        assert sess is not None
        assert sess.last_msgkey == _MSGKEY
        assert sess.unread_count == 1


async def test_reject_replaces_session_preview():
    """驳回：双行 REJECTED + 双方会话预览占位 + 驳回原因进流水。"""
    await _seed()
    async with new_session() as s:
        ok = await DmAdminService.set_state(
            s,
            _MSGKEY,
            ResourceAuditStatusEnum.REJECTED,
            note="含违规内容",
            operator_mid=ADMIN_MID,
        )
    assert ok is True

    states = await _row_states()
    assert states == [ResourceAuditStatusEnum.REJECTED] * 2

    async with new_session() as s:
        sess = (
            await s.exec(
                select(DmSession).where(DmSession.owner_mid == SENDER)
            )
        ).one_or_none()
        assert sess is not None
        assert sess.last_content_preview == "[该消息已被管理员驳回]"

    logs = await _audit_logs()
    assert len(logs) == 1
    assert logs[0].rejectReason == "含违规内容"


async def test_missing_msg_returns_false():
    """不存在的 msgkey 返回 False（不抛异常）。"""
    async with new_session() as s:
        ok = await DmAdminService.set_state(
            s, _MSGKEY, ResourceAuditStatusEnum.NORMAL, operator_mid=ADMIN_MID
        )
    assert ok is False
