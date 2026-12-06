"""动态（DYNAMIC）审核状态机（阶段三）。

资源定位：`bizType=DYNAMIC`，`bizId=dynId`。

环节（`flows()`）：

- `content_manual`：人工内容审核——通过 / 驳回，**决定可见性**（联动主 `auditStatus`）；
- `report`：举报处置——下架（HIDE），同样联动主状态置 HIDDEN。

自动文本审核在发布链路完成（`_decide_content_audit` 直接把初始态定为
`NORMAL`（直发）/ `AUDITING`（进人工），并以 `CREATE` 流水落库），不构成
一次独立的审核态迁移，故不注册为 Flow。

同事务副作用（`on_enter`）：Feed 元数据同步、FORWARD 源动态 `repostCount ±1`、
驳回原因写入。通知仍在服务层 `commit()` 之后弱依赖投递。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.enums import MomentTypeEnum, ResourceAuditStatusEnum
from app.services.moderation.flow import AuditFlow
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["DynamicAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction


class DynamicAuditMachine(ResourceAuditMachine):
    """动态审核状态机（可见性主状态 + FORWARD 源计数副作用）。"""

    biz_type = InteractionBizTypeEnum.DYNAMIC
    FLOW_NAME = "content_manual"

    TRANSITIONS = (
        # 人工审核：待审 -> 通过 / 驳回；已驳回可重新通过（重审）
        Transition(_S.AUDITING, _A.APPROVE, _S.NORMAL),
        Transition(_S.REJECTED, _A.APPROVE, _S.NORMAL),
        Transition(_S.AUDITING, _A.REJECT, _S.REJECTED),
        Transition(_S.NORMAL, _A.REJECT, _S.REJECTED),
        # 举报处置：下架（已下架不再迁移，由调用方用 can_transition 守卫）
        Transition(_S.NORMAL, _A.HIDE, _S.HIDDEN),
        Transition(_S.AUDITING, _A.HIDE, _S.HIDDEN),
        Transition(_S.REJECTED, _A.HIDE, _S.HIDDEN),
    )

    def biz_id_of(self, row: Any) -> int:
        return int(row.dynId)

    @classmethod
    def flows(cls) -> tuple[AuditFlow, ...]:
        return (
            AuditFlow(
                name="content_manual",
                machine=cls,
                state_attr=cls.state_attr,
                affects_primary=True,
                when_primary=cls.primary_map,
            ),
            AuditFlow(
                name="report",
                machine=cls,
                state_attr=cls.state_attr,
                affects_primary=True,
                when_primary={_S.HIDDEN: _S.HIDDEN},
            ),
        )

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
        """进入目标态的同事务副作用（Feed 同步 / FORWARD 源计数 / 驳回原因）。"""
        from app.services.moment.moment_audit import _sync_resource_feed
        from app.services.moment.moment_stat import MomentStatService

        now = datetime.now()
        if new_state is _S.NORMAL:
            row.pubTime = now
            row.updated_at = now
            await _sync_resource_feed(
                session,
                row.dynId,
                audit_status=_S.NORMAL,
                pub_time=now,
            )
            # FORWARD 首次过审：源动态 repostCount +1
            if row.dynType is MomentTypeEnum.FORWARD and row.repostSrcDynId:
                await MomentStatService.incr_repost_count(
                    session, row.repostSrcDynId, 1
                )
            return
        if new_state is _S.REJECTED:
            row.auditRejectReason = reason
            row.updated_at = now
            await _sync_resource_feed(session, row.dynId, audit_status=_S.REJECTED)
            # FORWARD 由「已公开」翻回驳回：源动态 repostCount -1（避免重复扣减）
            if (
                row.dynType is MomentTypeEnum.FORWARD
                and row.repostSrcDynId
                and from_state is _S.NORMAL
            ):
                await MomentStatService.incr_repost_count(
                    session, row.repostSrcDynId, -1
                )
            return
        if new_state is _S.HIDDEN:
            await _sync_resource_feed(session, row.dynId, audit_status=_S.HIDDEN)
