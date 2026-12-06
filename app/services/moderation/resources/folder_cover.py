"""收藏夹封面审核单据状态机（阶段三，对齐头像单据）。

资源定位：`bizType=FOLDER_COVER`，`bizId=TFolderCoverAudit.pk`（审核单主键）。

同事务副作用（`on_enter`）：审核人 / 原因 / 审核时间落单据；通过时把新封面写入
公开收藏夹 `TFavoriteFolder.cover_url`（同库同事务，保证状态与封面原子一致）。

通知是弱依赖，仍在服务层 `commit()` 之后执行。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.models import InteractionBizTypeEnum

from app.models.enums import ResourceAuditStatusEnum
from app.services.moderation.resources.base import ResourceAuditMachine
from app.services.moderation.state_machine import ModerationAction, Transition

__all__ = ["FolderCoverAuditMachine"]

_S = ResourceAuditStatusEnum
_A = ModerationAction


class FolderCoverAuditMachine(ResourceAuditMachine):
    """收藏夹封面审核单状态机（通过写公开封面，驳回保留原封面）。"""

    biz_type = InteractionBizTypeEnum.FOLDER_COVER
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
        """进入目标态的同事务副作用：审核字段 + 通过时写公开封面。"""
        from app.models.db import TFavoriteFolder

        now = datetime.now()
        row.auditOperatorMid = actor_mid
        row.auditReason = remark if new_state is _S.NORMAL else (reason or remark)
        row.auditedAt = now
        row.updated_at = now

        if new_state is not _S.NORMAL:
            return
        folder = await session.get(TFavoriteFolder, row.folderId)
        if folder is None:
            # 同库同事务：收藏夹不存在时整笔回滚（历史行为保持一致）
            await session.rollback()
            raise ValueError("收藏夹不存在")
        folder.cover_url = row.newCover
        session.add(folder)
