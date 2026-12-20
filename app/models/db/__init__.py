"""数据库表模型（SQLModel table=True）集中导出。

Alembic 的 env.py 与启动期 Schema 校验都从这里导入，
新增表模型时只要在本文件导出，迁移自动生成即可感知。
"""

from app.models.db.admin_tbl import MessageAdmin
from app.models.db.avatar_audit_tbl import TUserAvatarAudit
from app.models.db.ban_tbl import UserBan
from app.models.db.bandit_arm_tbl import TFeedBanditArm
from app.models.db.base_tbl import ResourceBase, TimestampMixin
from app.models.db.comment_tbl import (
    CommentAction,
    CommentAt,
    CommentContent,
    CommentIndex,
    CommentReport,
    CommentSubject,
)
from app.models.db.deactivation_tbl import UserDeactivation
from app.models.db.dm_tbl import DmContentDeadLetter, DmMessageIndex, DmSession
from app.models.db.event_tbl import EventMessage, EventReadCursor
from app.models.db.favorite_tbl import (
    TFavoriteFolder,
    TResourceFavorite,
)
from app.models.db.feedback_tbl import TUserFeedback
from app.models.db.feed_event_tbl import TFeedEventLog
from app.models.db.feed_impression_tbl import TFeedImpression
from app.models.db.folder_cover_audit_tbl import TFolderCoverAudit
from app.models.db.follow_tag_tbl import UserFollowTag, UserFollowTagUser
from app.models.db.follow_tbl import UserFollow
from app.models.db.interaction_tbl import TInteractionStat, TInteractionViewLog
from app.models.db.resource_appeal_tbl import TResourceAppeal
from app.models.db.moment_tbl import (
    MomentAuthorQuality,
    TMoment,
    TMomentTopic,
    TMomentTopicRel,
)
from app.models.db.notify_tbl import NotifyCursor, NotifyMessage, NotifyState
from app.models.db.report_tbl import TUserReport
from app.models.db.resource_feed_tbl import TResourceFeed
from app.models.db.resource_tbl import (
    TResourceAuditLog,
    TResourceDislike,
    TResourceLike,
    TResourceReport,
)
from app.models.db.setting_tbl import UserActivity, UserMessageSetting
from app.models.db.space_privacy_tbl import TUserSpacePrivacy
from app.models.db.sys_config_tbl import SysConfig
from app.models.db.user_profile_audit_tbl import TUserProfileAudit

__all__ = [  # noqa: RUF022
    "CommentAction",
    "CommentAt",
    "CommentContent",
    "CommentIndex",
    # 评论
    "CommentReport",
    "CommentSubject",
    "TMoment",
    "TResourceLike",  # 原 TMomentLike，2.55.0 泛化为通用资源点赞明细
    "TResourceDislike",  # 原 TMomentDislike，2.55.0 泛化为通用资源点踩明细
    "MomentAuthorQuality",
    "TMomentTopic",
    "TMomentTopicRel",
    "TResourceReport",
    "TResourceAuditLog",
    # 收藏
    "TFavoriteFolder",
    "TResourceFavorite",  # 原 TMomentFavorite，2.55.0 泛化为通用资源收藏明细
    # 通用交互计数（2.17.0；2.36.0 起动态并入）
    "TInteractionStat",
    # 通用浏览去重（2.23.0）
    "TInteractionViewLog",
    # 通用资源 Feed 元数据（2.36.0）
    "TResourceFeed",
    # 通用 Feed 曝光记录（2.47.0，曝光去重防重复刷到）
    "TFeedImpression",
    # Feed 行为事件流水（2.66.0，推荐模型训练样本源）
    "TFeedEventLog",
    # LinUCB 臂参数（2.66.0，上下文探索）
    "TFeedBanditArm",
    "DmContentDeadLetter",
    "DmMessageIndex",
    # 私信
    "DmSession",
    # 事件提醒
    "EventMessage",
    "EventReadCursor",
    # 消息管理端权限
    "MessageAdmin",
    "NotifyCursor",
    # 系统通知
    "NotifyMessage",
    "NotifyState",
    "TimestampMixin",
    "ResourceBase",
    # 头像更换审核
    "TUserAvatarAudit",
    # 收藏夹封面审核（2.28.0）
    "TFolderCoverAudit",
    # 用户资料审核（2.72.0：昵称 / 签名，先发后审）
    "TUserProfileAudit",
    # 用户反馈（全站统一：用户端提交 + 管理端 CRUD）
    "TUserFeedback",
    # 统一举报（2.14.0）
    "TUserReport",
    # 运行时系统配置（2.64.0）
    "SysConfig",
    "UserActivity",
    # 用户封禁（审核联动）
    "UserBan",
    # 用户关注 / 拉黑
    "UserFollow",
    # 关注分组（tag）与分组-成员关系
    "UserFollowTag",
    "UserFollowTagUser",
    # 设置与活跃度
    "UserMessageSetting",
    # 空间对外可见性（2.58.0）
    "TUserSpacePrivacy",
    # 用户注销冷静期（两阶段注销）
    "UserDeactivation",
]
