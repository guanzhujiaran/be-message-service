"""用户资料（昵称 / 个性签名）审核单据状态机（2.72.0）。

与头像 / 封面的「先审后发」相反，资料字段是**先发后审**：用户改资料即时生效，
单据以 **`NORMAL`（已通过）为起点**，管理端只能做事后处置——驳回 / 下架，以及恢复：

- `NORMAL --REJECT--> REJECTED`：驳回（回滚 pptr 公开字段到变更前值）；
- `NORMAL --HIDE--> HIDDEN`：下架（同上，处置力度更重）；
- `REJECTED / HIDDEN --APPROVE--> NORMAL`：恢复（把 `value` 写回 pptr）；
- `AUDITING --APPROVE/REJECT--> NORMAL/REJECTED`：为将来「先审后发」预留
  （例如风控画像高危时的强制待审），当前链路不会产生 `AUDITING`。

资源定位：`bizType=USER_PROFILE`，`bizId=TUserProfileAudit.pk`（同一用户 uname /
sign 各一张单，故不能用 mid 作 bizId）。

同事务副作用（`on_enter`）：处置人 / 原因 / 处置时间落单据。
**pptr 公开字段的回滚 / 写回与站内通知是弱依赖**，仍在服务层 `commit()` 之后执行。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["UserProfileAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction


class UserProfileAuditMachine(ResourceAuditMachine):
    """用户资料审核单状态机（起点 `NORMAL`，事后可驳回 / 下架 / 恢复）。"""

    biz_type = InteractionBizTypeEnum.USER_PROFILE
    FLOW_NAME = "content_manual"

    TRANSITIONS = (
        # 先发后审：变更即通过，管理端事后处置
        Transition(_S.NORMAL, _A.REJECT, _S.REJECTED),
        Transition(_S.NORMAL, _A.HIDE, _S.HIDDEN),
        # 恢复（驳回 / 下架 → 通过）
        Transition(_S.REJECTED, _A.APPROVE, _S.NORMAL),
        Transition(_S.HIDDEN, _A.APPROVE, _S.NORMAL),
        # 预留：将来对高危用户走「先审后发」时使用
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
        """进入目标态的同事务副作用：写处置人 / 原因 / 处置时间。"""
        row.auditOperatorMid = actor_mid
        # 通过（恢复）时原因是"备注"，驳回 / 下架时优先用处置原因
        row.auditReason = remark if new_state is _S.NORMAL else (reason or remark)
        row.auditedAt = datetime.now()
        if new_state is _S.NORMAL:
            # 恢复：处置痕迹保留在流水里，单据上只留最后一次生效时间
            row.updated_at = datetime.now()
