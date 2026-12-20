"""评论内容审核（兼容层）。

历史上这里维护过一套独立的 DFA 词库，与统一审核引擎 `app.services.audit.word_filter`
形成「双词表」：管理端热加载只刷其中一份，另一份仍按旧词判定，行为不一致。

现在本模块**只做委托**：词表唯一来源是 `app.services.audit.word_filter`，
对外保留原 `(state, hit_words)` 签名兼容既有调用方 / 测试。
高危词 → REJECTED；中危词 → AUDITING；其余 → NORMAL。
词库加载失败时 `word_filter.match()` 降级为空匹配，这里自然放行、不误杀。
"""

from app.models.enums import ResourceAuditStatusEnum
from app.services.audit.word_filter import WordLevel, word_filter


def reload_words(high_risk: list[str], suspect: list[str]) -> None:
    """兼容旧签名：高危 → high，疑似 → medium（统一词库热加载）。"""
    word_filter.reload_words(high=high_risk, medium=suspect, low=None)


def audit_text(message: str) -> tuple[ResourceAuditStatusEnum, list[str]]:
    """兼容旧签名的评论审核：返回 `(state, hit_words)`。"""
    if not message:
        return ResourceAuditStatusEnum.NORMAL, []

    hits = word_filter.match(message)
    high = tuple(hits.value_of(WordLevel.HIGH) or ())
    if high:
        return ResourceAuditStatusEnum.REJECTED, list(high)
    medium = tuple(hits.value_of(WordLevel.MEDIUM) or ())
    if medium:
        return ResourceAuditStatusEnum.AUDITING, list(medium)
    return ResourceAuditStatusEnum.NORMAL, []


__all__ = ["audit_text", "reload_words"]
