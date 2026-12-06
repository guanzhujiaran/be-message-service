"""话题（TOPIC）审核状态机（阶段三）。

资源定位：`bizType=TOPIC`，`bizId=topicId`。

话题创建即 `AUDITING`（先审后发），只有一条人工审核环节：
`AUDITING --approve--> NORMAL`（写 `pubTime`，进话题广场）/ `AUDITING --reject--> REJECTED`。
已处理的话题不可重复审核（无 `NORMAL -> X` 迁移，由迁移表拦截）。

话题无 `HIDDEN` / `DELETED` 流转，故迁移表只覆盖待审两种出口。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["TopicAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction


class TopicAuditMachine(ResourceAuditMachine):
    """话题审核状态机（通过写 pubTime，驳回写原因）。"""

    biz_type = InteractionBizTypeEnum.TOPIC
    FLOW_NAME = "content_manual"

    TRANSITIONS = (
        Transition(_S.AUDITING, _A.APPROVE, _S.NORMAL),
        Transition(_S.AUDITING, _A.REJECT, _S.REJECTED),
    )

    def biz_id_of(self, row: Any) -> int:
        return int(row.topicId)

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
        """进入目标态的同事务副作用：通过写 `pubTime`，驳回写原因。"""
        now = datetime.now()
        row.updated_at = now
        if new_state is _S.NORMAL:
            row.pubTime = now
        elif new_state is _S.REJECTED:
            row.auditRejectReason = reason
