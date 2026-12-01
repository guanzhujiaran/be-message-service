"""审核结果 → 站内系统通知（给作者）。

两类入口：

1. `send_audit_notice`：**自动审核**未通过 / 进入人工审核时通知（沿用旧行为，
   通知里出现的敏感词全部打码）；
2. `send_audit_result_notice`：**人工审核状态变更**（通过 / 驳回 / 下架 / 恢复）
   的统一通知入口（2.71.0）。各审核域在状态实际变化后调用，保证
   「所有需要后台审核的内容，审核状态变更都会站内通知用户」。

标题带资源 ID（如「动态审核通过（#123）」），便于用户区分同类型的多条内容；
`send_to_user` 本身不判重，重复通知由调用方「状态是否真的变化」保证。

弱依赖：发通知失败不影响主流程（NotifyService.send_to_user 内部已捕获异常）。
"""

from __future__ import annotations

from app.models.enums import AuditNoticeOutcomeEnum, NotifyLevelEnum
from app.services.audit.engine import AuditResult
from app.services.audit.mask import mask_text
from app.services.message.insite.notify import NotifyService

# 未通过审核时的统一标题前缀（各资源拼接，如「动态」/「评论」）
DEFAULT_REJECT_TITLE = "内容未通过审核"


async def send_audit_notice(
    author_mid: int,
    result: AuditResult,
    *,
    subject_label: str = "内容",
    content_excerpt: str | None = None,
    jump_url: str | None = None,
    creator_mid: int = 0,
) -> None:
    """根据审核结果给作者发站内系统通知。

    Args:
        author_mid: 内容作者 mid（通知接收人）。
        result: 统一审核引擎的结果（decision / reason）。
        subject_label: 内容类型标签，如「动态」「评论」「话题」，用于标题与首句。
        content_excerpt: 被审内容简短摘录（可选，摘录取自作者原文，
            展示前会把命中的敏感词打码）。
        jump_url: 站内跳转目标（前端路由串 / 外链，可选）。
        creator_mid: 通知发起方（0 = 系统）。
    """
    if result.passed:
        # 自动通过无需通知
        return

    # 摘录取自原文：先把命中词打码，避免通知里二次暴露完整敏感词
    if content_excerpt:
        content_excerpt = mask_text(content_excerpt, result.all_hit_words)
    reason = (result.reason or "").strip()
    if result.need_manual:
        title = f"{subject_label}进入人工审核"
        lines = [f"您的{subject_label}已提交，正在等待人工审核，请耐心等待。"]
        if content_excerpt:
            lines.append(f"内容：{content_excerpt}")
        if reason:
            lines.append(f"原因：{reason}")
    else:
        title = f"{subject_label}未通过审核"
        lines = [f"您的{subject_label}因命中平台审核规则，未能通过发布。"]
        if content_excerpt:
            lines.append(f"内容：{content_excerpt}")
        if reason:
            lines.append(f"原因：{reason}")

    await NotifyService.send_to_user(
        mid=author_mid,
        title=title,
        content="\n".join(lines),
        level=NotifyLevelEnum.IMPORTANT,
        jump_url=jump_url,
        creator_mid=creator_mid,
    )


# 人工审核各结果对应的标题后缀与正文首句（统一文案，避免各域自造措辞）
_OUTCOME_TITLE: dict[AuditNoticeOutcomeEnum, str] = {
    AuditNoticeOutcomeEnum.APPROVED: "审核通过",
    AuditNoticeOutcomeEnum.REJECTED: "未通过审核",
    AuditNoticeOutcomeEnum.HIDDEN: "已被下架",
    AuditNoticeOutcomeEnum.RESTORED: "已恢复展示",
}

_OUTCOME_SENTENCE: dict[AuditNoticeOutcomeEnum, str] = {
    AuditNoticeOutcomeEnum.APPROVED: "您的{subject}已通过审核，现已正常展示。",
    AuditNoticeOutcomeEnum.REJECTED: "您的{subject}未通过审核，请修改后重新提交。",
    AuditNoticeOutcomeEnum.HIDDEN: "您的{subject}已被管理员下架，当前对所有用户不可见。",
    AuditNoticeOutcomeEnum.RESTORED: "您的{subject}已恢复展示。",
}


async def send_audit_result_notice(
    author_mid: int,
    *,
    subject_label: str,
    resource_id: int | str,
    outcome: AuditNoticeOutcomeEnum,
    reason: str | None = None,
    jump_url: str | None = None,
    excerpt: str | None = None,
    creator_mid: int = 0,
) -> None:
    """人工审核状态变更 → 站内系统通知作者（统一入口，2.71.0）。

    Args:
        author_mid: 内容作者 mid（通知接收人）。
        subject_label: 内容类型标签，如「动态」「评论」「话题」「动作」。
        resource_id: 资源主键（写进标题，便于用户区分同类型的多条内容）。
        outcome: 审核结果（通过 / 驳回 / 下架 / 恢复）。
        reason: 管理员填写的原因 / 审批意见（可空）。
        jump_url: 站内跳转目标（前端路由串，可空）。
        excerpt: 内容摘要（调用方负责截断；人工审核场景直接展示原文摘要，
            与评论下架通知保持一致）。
        creator_mid: 通知发起方（0 = 系统，管理员操作时传管理员 mid）。
    """
    reason = (reason or "").strip()
    title = f"{subject_label}{_OUTCOME_TITLE[outcome]}（#{resource_id}）"
    lines = [
        _OUTCOME_SENTENCE[outcome].format(subject=subject_label),
    ]
    if excerpt:
        lines.append(f"内容：{excerpt}")
    if reason:
        # 通过/恢复时管理员备注属"处理说明"，驳回/下架时属"原因"
        label = "原因" if outcome in (
            AuditNoticeOutcomeEnum.REJECTED,
            AuditNoticeOutcomeEnum.HIDDEN,
        ) else "说明"
        lines.append(f"{label}：{reason}")

    level = (
        NotifyLevelEnum.IMPORTANT
        if outcome
        in (AuditNoticeOutcomeEnum.REJECTED, AuditNoticeOutcomeEnum.HIDDEN)
        else NotifyLevelEnum.NORMAL
    )
    await NotifyService.send_to_user(
        mid=author_mid,
        title=title,
        content="\n".join(lines),
        level=level,
        jump_url=jump_url,
        creator_mid=creator_mid,
    )


__all__ = [
    "DEFAULT_REJECT_TITLE",
    "send_audit_notice",
    "send_audit_result_notice",
]
