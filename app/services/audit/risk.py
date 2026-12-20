"""用户风控画像装配（给 `audit_text(risk=...)` 用）。

把分散在几张表里的风险信号收敛成唯一的 `UserRisk`：
- `msg_user_ban`：按服务维度（comment / dm）取**当前生效**的封禁（实时判到期）；
- `moment_author_quality.violationCount`：被驳回 / 下架累计；
- `moment_author_quality.currentLevel`：pptr 等级由定时任务同步进本库，
  Lv1~Lv2 视为低等级新号（无记录/unknown 不从严，避免误伤新用户）。

进程内短 TTL 缓存：发布是高频动作，30 秒内同一 (mid, service) 复用同一份画像；
封禁/解封后最多 30 秒生效，符合「从严有轻微延迟但不误杀」的取舍。
"""

from __future__ import annotations

import datetime
import time
from typing import Final

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.models.db.ban_tbl import UserBan
from app.models.db.moment_tbl import MomentAuthorQuality
from app.models.enums import BanStatusEnum
from app.services.audit.engine import UserRisk

_CACHE_TTL_SEC: Final = 30
_CACHE: dict[tuple[int, str], tuple[float, UserRisk]] = {}

# 服务维度 → 封禁记录里的服务名；其它服务只取违规数/等级，不查封禁表
_BAN_SERVICE: Final[dict[str, str]] = {
    "comment": "comment",
    "dm": "dm",
}


def clear_risk_cache() -> None:
    """清空进程内风控缓存（管理端解封/改判后可主动调用，测试也用得到）。"""
    _CACHE.clear()


def _service_like(service: str):
    """MySQL JSON 列不能直接 LIKE，先 CAST 成字符串再匹配数组元素。"""
    return cast(UserBan.ban_services, String).like(f'%"{service}"%')


def _is_active(ban: UserBan, now: datetime.datetime) -> bool:
    if ban.status != BanStatusEnum.ACTIVE:
        return False
    return ban.banned_until is None or ban.banned_until > now


async def resolve_user_risk(session: AsyncSession, mid: int, service: str) -> UserRisk:
    """按服务维度装配用户风控画像（弱依赖：任何查询异常都降级为无风险）。"""
    key = (int(mid), str(service))
    cached = _CACHE.get(key)
    now_mono = time.monotonic()
    if cached and cached[0] > now_mono:
        return cached[1]

    risk = UserRisk()
    try:
        ban_service = _BAN_SERVICE.get(service)
        if ban_service:
            now = datetime.datetime.now()
            rows = (
                await session.exec(
                    select(UserBan)
                    .where(col(UserBan.mid) == key[0])
                    .where(col(UserBan.status) == BanStatusEnum.ACTIVE)
                    .where(_service_like(ban_service))
                )
            ).all()
            risk = UserRisk(
                is_banned=any(_is_active(row, now) for row in rows),
                violation_count=risk.violation_count,
                is_low_level=risk.is_low_level,
            )

        quality = (
            await session.exec(
                select(MomentAuthorQuality).where(col(MomentAuthorQuality.mid) == key[0])
            )
        ).first()
        if quality:
            risk = UserRisk(
                is_banned=risk.is_banned,
                violation_count=int(quality.violationCount or 0),
                # 0 = 未知（同步任务尚未跑），不据此判低等级；Lv1~Lv2 从严
                is_low_level=0 < int(quality.currentLevel or 0) <= 2,
            )
    except Exception:
        # 风控是审核的增强项，查库失败不能阻断发布：降级为无风险
        risk = UserRisk()

    _CACHE[key] = (now_mono + _CACHE_TTL_SEC, risk)
    return risk


__all__ = ["clear_risk_cache", "resolve_user_risk"]
