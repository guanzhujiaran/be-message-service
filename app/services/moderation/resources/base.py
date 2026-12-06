"""资源审核状态机基类（阶段三）：把审核骨架接到具体资源的最小公共件。

本基类给"某个业务资源 / 单据"补齐三件与资源无关的公共能力，子类因此只声明
**本资源自己的差异**：

1. `biz_type`：资源类型（`InteractionBizTypeEnum`，与 `(bizType, bizId)` 唯一资源
   定位一致，遵守"举报资源唯一性"规则，不另造来源枚举）；
2. `biz_id_of(row)`：资源 id 取法（动态=dynId / 评论=rpid / 私信=msgkey / 单据=pk）；
3. `TRANSITIONS` + `on_enter`：合法流转表与**同事务**副作用。

公共能力由本基类统一实现，禁止各资源重复手写：

- **统一审核流水**：`_write_audit_log` 写 `TResourceAuditLog`（动作映射集中在
  `_ACTION_TO_LOG`，各资源不得自行挑 `actionType`）；
- **单环节编排入口**：`flows()` 声明本资源的审核环节，`run()` 经
  `AuditFlowOrchestrator` 唯一入口迁移（主状态由编排器联动，见 `flow.py`）。

> 当环节直接作用在主行（`state_attr` 与主状态列同名 `auditStatus`）时，机器与
> 编排器写的是同一列、同一值，写入幂等。
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Mapping
from typing import Any, ClassVar

from bili_common.models import InteractionBizTypeEnum

from app.models.db import TResourceAuditLog
from app.models.enums import (
    MomentAuditLogActionEnum,
    MomentAuditLogOperatorRoleEnum,
    ResourceAuditStatusEnum,
)
from app.services.moderation.flow import AuditFlow, AuditFlowOrchestrator
from app.services.moderation.state_machine import (
    AuditStateMachine,
    ModerationAction,
)

__all__ = [
    "ACTION_TO_LOG",
    "IDENTITY_PRIMARY_MAP",
    "STATE_TO_ACTION",
    "ResourceAuditMachine",
    "action_for_state",
]


#: 语义动作 -> 流水动作类型（唯一映射；下架 = HIDE，不复用 DELETE）
ACTION_TO_LOG: Mapping[ModerationAction, MomentAuditLogActionEnum] = {
    ModerationAction.APPROVE: MomentAuditLogActionEnum.APPROVE,
    ModerationAction.REJECT: MomentAuditLogActionEnum.REJECT,
    ModerationAction.HIDE: MomentAuditLogActionEnum.HIDE,
}

#: 环节结果 -> 主状态 的默认映射：环节态即主状态（可见性由该环节直接决定）
IDENTITY_PRIMARY_MAP: Mapping[ResourceAuditStatusEnum, ResourceAuditStatusEnum] = {
    state: state for state in ResourceAuditStatusEnum
}

#: 管理端「目标状态 -> 语义动作」唯一映射（pass/restore 都是 APPROVE -> NORMAL；
#: `AUDITING` 不是人工可置位目标，故不在表内）
STATE_TO_ACTION: Mapping[ResourceAuditStatusEnum, ModerationAction] = {
    ResourceAuditStatusEnum.NORMAL: ModerationAction.APPROVE,
    ResourceAuditStatusEnum.REJECTED: ModerationAction.REJECT,
    ResourceAuditStatusEnum.HIDDEN: ModerationAction.HIDE,
}


def action_for_state(state: ResourceAuditStatusEnum) -> ModerationAction:
    """把管理端传入的目标状态翻译成语义动作（唯一入口，避免各服务手写映射）。"""
    try:
        return STATE_TO_ACTION[state]
    except KeyError:
        raise ValueError(f"不支持的审核目标状态: {state.name}") from None


class ResourceAuditMachine(AuditStateMachine):
    """具体资源审核状态机的公共基类。"""

    #: 资源类型（`TResourceAuditLog.bizType`）
    biz_type: ClassVar[InteractionBizTypeEnum]

    #: 默认环节名（单据 / 话题 / 评论 / 私信只有一个"人工审核"环节时用它）
    FLOW_NAME: ClassVar[str] = "content_manual"

    #: 环节结果 -> 主 `auditStatus`（默认恒等：环节直接决定可见性）
    primary_map: ClassVar[Mapping[ResourceAuditStatusEnum, ResourceAuditStatusEnum]] = (
        IDENTITY_PRIMARY_MAP
    )

    # ---- 子类声明：资源 id ----

    @abstractmethod
    def biz_id_of(self, row: Any) -> int:
        """取资源的数值 id（写流水 `bizId` 用）。"""

    # ---- 公共实现：读当前态 / 环节 / 编排入口 ----

    def native_state_of(self, row: Any) -> ResourceAuditStatusEnum:
        """读 row 当前审核态 -> 语义态（各资源审核列已统一为 `ResourceAuditStatusEnum`）。"""
        return ResourceAuditStatusEnum(int(getattr(row, self.state_attr)))

    @classmethod
    def flows(cls) -> tuple[AuditFlow, ...]:
        """本资源支持的审核环节（默认一个 `content_manual` 环节）。"""
        return (
            AuditFlow(
                name=cls.FLOW_NAME,
                machine=cls,
                state_attr=cls.state_attr,
                affects_primary=True,
                when_primary=cls.primary_map,
            ),
        )

    @classmethod
    async def run(
        cls,
        session: Any,
        row: Any,
        *,
        action: ModerationAction,
        actor_mid: int,
        reason: str | None = None,
        remark: str | None = None,
        flow: str | None = None,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> ResourceAuditStatusEnum:
        """经编排器执行一次环节迁移（业务侧的**唯一**调用入口）。

        Returns:
            迁移后的语义态。
        """
        orchestrator = AuditFlowOrchestrator(primary=row, flows=list(cls.flows()))
        return await orchestrator.run_flow(
            session,
            row,
            flow or cls.FLOW_NAME,
            action=action,
            actor_mid=actor_mid,
            reason=reason,
            remark=remark,
            client_ip=client_ip,
            user_agent=user_agent,
        )

    # ---- 公共实现：统一审核流水 ----

    async def _write_audit_log(
        self,
        session: Any,
        row: Any,
        *,
        from_state: ResourceAuditStatusEnum,
        to_state: ResourceAuditStatusEnum,
        action: ModerationAction,
        actor_mid: int,
        reason: str | None,
        remark: str | None,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """把本次流转写入通用审核流水 `TResourceAuditLog`（与状态变更同事务）。"""
        session.add(
            TResourceAuditLog(
                bizType=self.biz_type,
                bizId=self.biz_id_of(row),
                mid=actor_mid,
                operatorRole=MomentAuditLogOperatorRoleEnum.ADMIN,
                fromStatus=from_state,
                toStatus=to_state,
                actionType=ACTION_TO_LOG[action],
                rejectReason=(
                    reason
                    if action in (ModerationAction.REJECT, ModerationAction.HIDE)
                    else None
                ),
                remark=remark,
                clientIp=client_ip,
                userAgent=user_agent,
            )
        )
