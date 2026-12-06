"""私信（DM）审核状态机（阶段三）。

资源定位：`bizType=DM`，`bizId=msgkey`——**不是** `DmMessageIndex` 的主键：私信
写扩散给收发双方各一行，两行同一 msgkey、状态必须一致，故资源 id 取 msgkey。

写扩散双行如何"一次迁移"：`DmAuditUnit` 是双行的聚合视图，
`auditStatus` 的 setter 同步写全部行；因此 `transition()` 只执行一次、
`TResourceAuditLog` 只写一条，不会出现"一次审核两条流水"。

同事务副作用（`on_enter`）：驳回 / 下架时把会话列表最后一条预览替换为占位，
通过（`AUDITING -> NORMAL`）时刷新接收方会话快照并补未读。
通知是弱依赖，仍在服务层 `commit()` 之后执行。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.db import DmMessageIndex
from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["DmAuditMachine", "DmAuditUnit"]

_S = ResourceAuditStatusEnum
_A = ModerationAction

_FROM_STATES = (_S.NORMAL, _S.AUDITING, _S.REJECTED, _S.HIDDEN)

_ACTION_TARGET = {
    _A.APPROVE: _S.NORMAL,
    _A.REJECT: _S.REJECTED,
    _A.HIDE: _S.HIDDEN,
}

#: 被处置后在会话列表预览里展示的占位文案
PREVIEW_PLACEHOLDER = {
    _S.REJECTED: "[该消息已被管理员驳回]",
    _S.HIDDEN: "[该消息已被管理员下架]",
}


class DmAuditUnit:
    """私信写扩散双行的审核态聚合视图（同一 msgkey 的收发两行）。

    `auditStatus` 读写落在全部行上，使状态机把"一条私信"当作单个审核对象处理。
    """

    def __init__(self, rows: Sequence[DmMessageIndex]) -> None:
        if not rows:
            raise ValueError("私信不存在")
        self.rows: tuple[DmMessageIndex, ...] = tuple(rows)

    @property
    def msgkey(self) -> int:
        return int(self.rows[0].msgkey)

    @property
    def auditStatus(self) -> ResourceAuditStatusEnum:
        return self.rows[0].auditStatus

    @auditStatus.setter
    def auditStatus(self, state: ResourceAuditStatusEnum) -> None:
        for r in self.rows:
            r.auditStatus = state

    @property
    def sender_row(self) -> DmMessageIndex:
        """发送方视角那一行（`owner_mid == sender_uid`）。"""
        return next(
            (r for r in self.rows if r.owner_mid == r.sender_uid), self.rows[0]
        )

    @property
    def receiver_row(self) -> DmMessageIndex | None:
        """接收方视角那一行（`owner_mid != sender_uid`）。"""
        return next((r for r in self.rows if r.owner_mid != r.sender_uid), None)


class DmAuditMachine(ResourceAuditMachine):
    """私信审核状态机（双行同步 + 会话预览 / 快照副作用）。"""

    biz_type = InteractionBizTypeEnum.DM
    FLOW_NAME = "content_manual"

    TRANSITIONS = tuple(
        Transition(from_state, action, to_state)
        for from_state in _FROM_STATES
        for action, to_state in _ACTION_TARGET.items()
    )

    def biz_id_of(self, row: Any) -> int:
        return int(row.msgkey)

    async def on_enter(
        self,
        session: Any,
        row: Any,
        new_state: ResourceAuditStatusEnum,
        *,
        from_state: ResourceAuditStatusEnum | None = None,
        action: ModerationAction,
        actor_mid: int,
        reason: str | None,
        remark: str | None,
    ) -> None:
        """进入目标态的同事务副作用：会话预览占位 / 接收方会话快照。"""
        unit: DmAuditUnit = row
        placeholder = PREVIEW_PLACEHOLDER.get(new_state)
        if placeholder:
            for r in unit.rows:
                await _sync_session_preview(
                    session, r.owner_mid, r.talker_mid, unit.msgkey, placeholder
                )
            return

        # 审核通过（auditing -> normal）：接收方会话快照刷新为真实内容并补未读，
        # 使「先审后发」的私信在通过后对接收方正常浮现。
        if from_state is _S.AUDITING and new_state is _S.NORMAL:
            receiver = unit.receiver_row
            if receiver is None:
                return
            sess = await _load_session(
                session, receiver.owner_mid, receiver.talker_mid
            )
            if sess is None:
                return
            sess.last_msgkey = receiver.msgkey
            sess.last_content_preview = receiver.content_preview
            sess.last_msg_ts = receiver.msg_ts
            sess.last_sender_uid = receiver.sender_uid
            sess.unread_count += 1
            sess.updated_at = datetime.now()
            session.add(sess)


async def _sync_session_preview(
    session: Any,
    owner_mid: int,
    talker_mid: int,
    msgkey: int,
    text: str,
) -> None:
    """仅当该会话的最后一条消息正是被处置的这条时，更新预览占位。"""
    sess = await _load_session(session, owner_mid, talker_mid)
    if sess is not None and sess.last_msgkey == msgkey:
        sess.last_content_preview = text
        sess.updated_at = datetime.now()
        session.add(sess)


async def _load_session(session: Any, owner_mid: int, talker_mid: int):
    """按 owner/talker 取会话行（会话对象封装在 dm 服务内，懒导入避免环）。"""
    from app.services.message.dm.dm import DmSessionObject

    return await DmSessionObject(session, owner_mid, talker_mid).load()
