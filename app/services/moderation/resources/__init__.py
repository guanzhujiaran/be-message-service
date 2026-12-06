"""各资源审核状态机（阶段三，见 `docs/be-message-审核状态机OOP重构方案.md` §9/§10）。

每个审核对象一个状态机，统一继承 `ResourceAuditMachine`（`biz_type` + `biz_id_of`
+ 统一写 `TResourceAuditLog`），业务侧**只经**其 `run()` 走一次迁移：

    await AvatarAuditMachine.run(
        session, row, action=ModerationAction.APPROVE, actor_mid=admin_mid
    )

资源定位一律 `(bizType, bizId)`（举报资源唯一性规则）：

| 资源 | bizType | bizId | 环节 |
|---|---|---|---|
| 动态 | DYNAMIC | dynId | content_manual（人工）/ report（举报下架） |
| 话题 | TOPIC | topicId | content_manual |
| 头像单据 | AVATAR | 审核单 pk | content_manual |
| 封面单据 | FOLDER_COVER | 审核单 pk | content_manual |
| 评论 | COMMENT | rpid | content_manual |
| 私信 | DM | msgkey | content_manual |
| 用户资料 | USER_PROFILE | 审核单 pk | content_manual（起点 NORMAL，事后处置）|
"""

from app.services.moderation.resources.avatar import AvatarAuditMachine
from app.services.moderation.resources.base import (
    ACTION_TO_LOG,
    STATE_TO_ACTION,
    ResourceAuditMachine,
    action_for_state,
)
from app.services.moderation.resources.comment import CommentAuditMachine
from app.services.moderation.resources.dm import DmAuditMachine, DmAuditUnit
from app.services.moderation.resources.dynamic import DynamicAuditMachine
from app.services.moderation.resources.folder_cover import FolderCoverAuditMachine
from app.services.moderation.resources.topic import TopicAuditMachine
from app.services.moderation.resources.user_profile import UserProfileAuditMachine

__all__ = [
    "ACTION_TO_LOG",
    "STATE_TO_ACTION",
    "AvatarAuditMachine",
    "CommentAuditMachine",
    "DmAuditMachine",
    "DmAuditUnit",
    "DynamicAuditMachine",
    "FolderCoverAuditMachine",
    "ResourceAuditMachine",
    "TopicAuditMachine",
    "UserProfileAuditMachine",
    "action_for_state",
]
