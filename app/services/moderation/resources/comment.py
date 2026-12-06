"""评论（COMMENT）审核状态机（阶段三）。

资源定位：`bizType=COMMENT`，`bizId=rpid`。

评论是"行内状态列"（`CommentIndex.auditStatus`），管理端可执行
通过（pass / restore）、驳回、下架三类动作，故迁移表覆盖
`NORMAL/AUDITING/REJECTED/HIDDEN --approve|reject|hide--> NORMAL/REJECTED/HIDDEN`。
`DELETED` 是作者删除（内容操作，非审核动作），不进迁移表。

同事务副作用（`on_enter`）：评论计数口径同步——评论区冗余计数
（`CommentSubject.root_count/all_count`）与动态统计 `TInteractionStat.commentCount`
随「是否可见」翻转 ±1，保证未审核评论不计入评论数量。
通知（驳回 / 下架 / 通过补偿互动通知）是弱依赖，仍在服务层 `commit()` 之后执行。
"""

from __future__ import annotations

from typing import Any

from bili_common.models import InteractionBizTypeEnum
from sqlmodel import col, select

from app.models.db import CommentSubject
from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["CommentAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction

#: 管理端可处置的起始态（`DELETED` 不在内：作者删除不是审核动作）
_FROM_STATES = (_S.NORMAL, _S.AUDITING, _S.REJECTED, _S.HIDDEN)

#: 动作 -> 目标态（pass/restore 都是 APPROVE -> NORMAL）
_ACTION_TARGET = {
    _A.APPROVE: _S.NORMAL,
    _A.REJECT: _S.REJECTED,
    _A.HIDE: _S.HIDDEN,
}


class CommentAuditMachine(ResourceAuditMachine):
    """评论审核状态机（可见性翻转同步评论 / 动态计数）。"""

    biz_type = InteractionBizTypeEnum.COMMENT
    FLOW_NAME = "content_manual"

    TRANSITIONS = tuple(
        Transition(from_state, action, to_state)
        for from_state in _FROM_STATES
        for action, to_state in _ACTION_TARGET.items()
    )

    def biz_id_of(self, row: Any) -> int:
        return int(row.rpid)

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
        """进入目标态的同事务副作用：可见性翻转时同步评论 / 动态计数。"""
        if from_state is None or from_state is new_state:
            return
        if row.type is not InteractionBizTypeEnum.DYNAMIC:
            return

        delta = _count_delta(from_state, new_state)
        if delta == 0:
            return
        await _sync_subject_count(
            session,
            row.oid,
            delta_all=delta,
            delta_root=(delta if row.root == 0 else 0),
        )
        await _sync_moment_comment_count(session, row.oid, delta)


def _count_delta(
    from_state: ResourceAuditStatusEnum,
    to_state: ResourceAuditStatusEnum,
) -> int:
    """可见性翻转 -> 计数增量（进入 NORMAL +1；离开 NORMAL -1；其余 0）。"""
    if to_state is _S.NORMAL:
        return 1
    if from_state is _S.NORMAL:
        return -1
    return 0


async def _sync_subject_count(
    session: Any,
    oid: int,
    *,
    delta_all: int,
    delta_root: int,
) -> None:
    """同步评论区的冗余计数（`CommentSubject.root_count` / `all_count`，floor 到 0）。"""
    subject = (
        await session.exec(
            select(CommentSubject).where(
                col(CommentSubject.oid) == oid,
                col(CommentSubject.type) == InteractionBizTypeEnum.DYNAMIC,
            )
        )
    ).one_or_none()
    if subject is None:
        return
    subject.all_count = max(subject.all_count + delta_all, 0)
    if delta_root:
        subject.root_count = max(subject.root_count + delta_root, 0)
    session.add(subject)


async def _sync_moment_comment_count(session: Any, oid: int, delta: int) -> None:
    """同步动态统计 `TInteractionStat.commentCount`（2.36.0 起统一）。"""
    from app.services.moment.moment_stat import MomentStatService

    await MomentStatService.ensure_stat_row(session, oid)
    if delta > 0:
        await MomentStatService.incr_stat(session, oid, "commentCount", delta)
    else:
        await MomentStatService.decr_stat(
            session, oid, "commentCount", floor_zero=True
        )
