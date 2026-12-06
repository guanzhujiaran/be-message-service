"""头像更换审核单据状态机（阶段三）。

资源定位：`bizType=AVATAR`，`bizId=TUserAvatarAudit.pk`（审核单主键——单据表每用户
多条历史，`(bizType,bizId)` 唯一确定"这一张申请单"）。

单据语义映射到统一枚举：`AUDITING`（待审，原 pending）/ `NORMAL`（已批准，原 approved）
/ `REJECTED`（驳回）。

同事务副作用（`on_enter`）：审核人、审核原因、审核时间落单据。
**跨库写公开头像（pptr）与通知是弱依赖**，仍在服务层 `commit()` 之后执行。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["AvatarAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction


class AvatarAuditMachine(ResourceAuditMachine):
    """头像审核单状态机（仅待审两种出口：通过 / 驳回）。"""

    biz_type = InteractionBizTypeEnum.AVATAR
    FLOW_NAME = "content_manual"

    TRANSITIONS = (
        Transition(_S.AUDITING, _A.APPROVE, _S.NORMAL),
        Transition(_S.AUDITING, _A.REJECT, _S.REJECTED),
    )

    def biz_id_of(self, row: Any) -> int:
        return int(row.pk)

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
        """进入目标态的同事务副作用：写审核人 / 原因 / 审核时间。"""
        now = datetime.now()
        row.auditOperatorMid = actor_mid
        # 通过时原因是"备注"，驳回时优先用驳回原因
        row.auditReason = remark if new_state is _S.NORMAL else (reason or remark)
        row.auditedAt = now
        row.updated_at = now
