"""热门抽奖榜单（2.64.0；2.67.0 一次返回卡片数据；2.71.0 拆第三方动态榜）。

支持三种口径（``rank_by``）：
- ``site``（默认）：统计窗口（默认近 7 天）内 ``TInteractionViewLog``（bizType=lottery）
  按资源统计**去重浏览人数**（每用户每资源一行，``COUNT(*)`` 即人数）降序，且仅保留
  尚未开奖的官方 / 预约 / 充电抽奖（经 crawler ``GetHotLotteryActiveIds`` 过滤）；
- ``site_third``：同上口径，但只统计第三方抽奖动态（bizType=others_lot_dyn，bizId=dynId），
  同样只保留未开奖动态（近 7 天发布近似口径）；
- ``bili``：crawler 抓取时 ``lotdata.participants`` 降序，仅统计进行中的
  官方 / 预约 / 充电抽奖，避免历史抽奖霸榜。

官方 / 预约 / 充电抽奖与第三方抽奖动态是**两个独立命名空间**（id 语义、卡片形态都不同），
因此不聚合：``site`` 只出抽奖卡片，``site_third`` 只出第三方动态卡片（2.71.0）。

2.72.0 起改为**服务端分页**（``page`` / ``page_size`` + ``total``），热门榜可以翻到
20 名之后：``site`` / ``site_third`` 用 ``COUNT(DISTINCT bizId)`` 作总数、浏览记录
聚合查询加 ``offset/limit``；``bili`` 由 crawler ``GetTopLotteryByParticipants``
（offset/limit + total）直接分页。卡片回捞失败的项仍剔除，因此当前页条数可能少于
``page_size``（total 不因此变化）。

各口径均再附 ``TInteractionStat`` 的累计浏览 / 点赞 / 收藏与评论系统实时评论数。
抽奖本体在 be-bilibili-crawler，本服务**不落库抽奖内容**：site 口径经
``GetLotteryDetailList`` 按热度 id 批量回捞卡片，site_third 口径经
``GetOthersLotDynDetailList`` 批量回捞第三方动态卡片，bili 口径直接使用
``GetTopLotteryByParticipants`` 返回的卡片，使 ``GET /interaction/hot-lotteries``
一次返回「排序指标 + 卡片」，前端首页不再二次调用 detail 域接口。
卡片缺失（查询失败 / 已删除）的项直接剔除。
"""

from datetime import datetime, timedelta

from bili_common.models import InteractionBizTypeEnum
from bili_common.rpc.lottery import LotteryCard, OthersLotDynCard
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.db import CommentSubject, TInteractionViewLog
from app.models.schemas.interaction import HotLotteryItem
from app.services.infrastructure.crawler_query import get_crawler_query_client
from app.services.moment.interaction import (
    BeMessageInteractionStatService as InteractionStatService,
)

__all__ = ["HotLotteryService"]

#: 热门榜卡片：官方 / 预约 / 充电抽奖（raw + extra_info）或第三方动态 item
HotLotteryCard = LotteryCard | OthersLotDynCard


class HotLotteryService:
    """热门抽奖榜（纯服务层，不含 HTTP 语义）。"""

    @staticmethod
    async def list_hot_lotteries(
        session: AsyncSession, *, window_days: int, page: int, page_size: int
    ) -> tuple[list[HotLotteryItem], int]:
        """按窗口内去重浏览人数返回热门抽奖排行榜（官方 / 预约 / 充电）的一页。

        Args:
            session: 异步会话。
            window_days: 浏览记录统计窗口（天）。
            page: 页码（从 1 开始）。
            page_size: 每页条数。

        Returns:
            ``(当前页榜单, 符合口径的总条数)``。窗口内无浏览记录时为 ``([], 0)``；
            卡片取不到的项被剔除，因此当前页条数可能少于 ``page_size``。
        """
        active_ids = (
            await get_crawler_query_client().get_hot_lottery_active_ids()
        ).lottery_ids
        if not active_ids:
            return [], 0
        recent_viewers, total = await HotLotteryService._recent_viewer_page(
            session,
            InteractionBizTypeEnum.LOTTERY,
            window_days=window_days,
            offset=(page - 1) * page_size,
            page_size=page_size,
            allowed_biz_ids=active_ids,
        )
        if not recent_viewers:
            return [], total
        biz_ids = list(recent_viewers)

        # 卡片内容：一次批量向 crawler 只读查询服务取数（2.67.0；弱依赖 —— 取不到
        # 卡片的项直接剔除，前端因此无需再调 detail 域接口，也不会渲染空壳卡片）
        cards_index = await get_crawler_query_client().get_lottery_cards(biz_ids)
        cards = {
            biz_id: card
            for biz_id in biz_ids
            if (card := cards_index.value_of(biz_id)) is not None
        }
        items = await HotLotteryService._assemble(
            session,
            InteractionBizTypeEnum.LOTTERY,
            biz_ids,
            recent_viewers,
            cards,
        )
        return items, total

    @staticmethod
    async def list_hot_others_lot_dyn_lotteries(
        session: AsyncSession, *, window_days: int, page: int, page_size: int
    ) -> tuple[list[HotLotteryItem], int]:
        """按窗口内去重浏览人数返回热门第三方抽奖动态榜的一页（2.71.0）。

        与 ``list_hot_lotteries`` 完全同构，唯一差异是资源类型
        ``others_lot_dyn``（bizId = B 站动态 dynId）与卡片回捞接口
        （``GetOthersLotDynDetailList``）。
        """
        active_ids = (
            await get_crawler_query_client().get_hot_lottery_active_ids()
        ).others_lot_dyn_ids
        if not active_ids:
            return [], 0
        recent_viewers, total = await HotLotteryService._recent_viewer_page(
            session,
            InteractionBizTypeEnum.OTHERS_LOT_DYN,
            window_days=window_days,
            offset=(page - 1) * page_size,
            page_size=page_size,
            allowed_biz_ids=active_ids,
        )
        if not recent_viewers:
            return [], total
        biz_ids = list(recent_viewers)

        cards_index = await get_crawler_query_client().get_others_lot_dyn_cards(
            biz_ids
        )
        cards = {
            biz_id: card
            for biz_id in biz_ids
            if (card := cards_index.value_of(biz_id)) is not None
        }
        items = await HotLotteryService._assemble(
            session,
            InteractionBizTypeEnum.OTHERS_LOT_DYN,
            biz_ids,
            recent_viewers,
            cards,
        )
        return items, total

    @staticmethod
    async def list_bili_hot_lotteries(
        session: AsyncSession, *, page: int, page_size: int
    ) -> tuple[list[HotLotteryItem], int]:
        """按爬虫抓取时的 B 站参与人数返回进行中热门抽奖的一页（降序）。

        数据源为 crawler 只读查询服务的 ``GetTopLotteryByParticipants``
        （2.72.0 起支持 offset/limit 与 total）：仅 status=unfinished 且未过开奖
        时间的官方 / 预约 / 充电抽奖，按 ``lotdata.participants``（抓取时快照，
        可能非实时）降序；本服务只补本站累计计数 / 评论数。
        """
        cards_list, total = (
            await get_crawler_query_client().get_top_lottery_cards_by_participants(
                limit=page_size, offset=(page - 1) * page_size
            )
        )
        if not cards_list:
            return [], total
        # crawler 已按 participants 排序；这里按卡片 raw 兜底排序（同页内保持稳定）
        cards_list.sort(
            key=lambda card: (
                card.raw.participants or 0,
                int(card.raw.lottery_id),
            ),
            reverse=True,
        )
        cards = {int(card.raw.lottery_id): card for card in cards_list}
        biz_ids = list(cards)
        items = await HotLotteryService._assemble(
            session, InteractionBizTypeEnum.LOTTERY, biz_ids, {}, cards
        )
        return items, total

    @staticmethod
    async def _recent_viewer_page(
        session: AsyncSession,
        biz_type: InteractionBizTypeEnum,
        *,
        window_days: int,
        offset: int,
        page_size: int,
        allowed_biz_ids: frozenset[int] | None = None,
    ) -> tuple[dict[int, int], int]:
        """窗口内浏览记录分页聚合：``({bizId: 去重浏览人数}, 符合口径的资源总数)``。

        每用户每资源一行（2.42.0 起），``COUNT(*)`` 即人数；``lastViewAt >= since``
        等价于「窗口内至少访问过一次」。时间边界按服务端本地时区计算，与库内
        TIMESTAMP 直接比较（与汇总类接口一致）。

        ``allowed_biz_ids`` 非空时只统计这些资源（热门榜用于过滤掉已开奖资源，
        保证分页与 total 口径一致）；为空集合时直接返回空结果。

        ``total`` 用 ``COUNT(DISTINCT bizId)`` 统计资源数（不是浏览记录行数），
        与 ``GROUP BY bizId`` 的行数口径一致，供前端渲染页码。
        """
        since = datetime.now() - timedelta(days=window_days)
        conditions = [
            col(TInteractionViewLog.bizType) == biz_type,
            col(TInteractionViewLog.lastViewAt) >= since,
        ]
        if allowed_biz_ids is not None:
            if not allowed_biz_ids:
                return {}, 0
            conditions.append(
                col(TInteractionViewLog.bizId).in_(list(allowed_biz_ids))
            )
        total = int(
            (
                await session.exec(
                    select(
                        func.count(func.distinct(col(TInteractionViewLog.bizId)))
                    ).where(*conditions)
                )
            ).one()
        )
        rows = (
            await session.exec(
                select(
                    col(TInteractionViewLog.bizId),
                    func.count(),
                )
                .where(*conditions)
                .group_by(col(TInteractionViewLog.bizId))
                .order_by(
                    func.count().desc(),
                    col(TInteractionViewLog.bizId).asc(),
                )
                .offset(offset)
                .limit(page_size)
            )
        ).all()
        return {int(biz_id): int(count) for biz_id, count in rows}, total

    @staticmethod
    async def _assemble(
        session: AsyncSession,
        biz_type: InteractionBizTypeEnum,
        biz_ids: list[int],
        recent_viewers: dict[int, int],
        cards: dict[int, HotLotteryCard],
    ) -> list[HotLotteryItem]:
        """补齐累计计数 / 评论数并装配榜单（三种口径共用）。"""
        if not biz_ids:
            return []

        counts = await InteractionStatService.batch_get_counts(
            session, biz_type, biz_ids
        )
        subjects = (
            await session.exec(
                select(CommentSubject).where(
                    col(CommentSubject.type) == biz_type,
                    col(CommentSubject.oid).in_(biz_ids),
                )
            )
        ).all()
        comment_counts = {int(s.oid): int(s.all_count) for s in subjects}

        items: list[HotLotteryItem] = []
        for biz_id in biz_ids:
            card = cards.get(biz_id)
            if card is None:
                continue
            items.append(
                HotLotteryItem(
                    bizId=str(biz_id),
                    recentViewCount=recent_viewers.get(biz_id, 0),
                    viewCount=counts.get(biz_id, {}).get("viewCount", 0),
                    likeCount=counts.get(biz_id, {}).get("likeCount", 0),
                    favoriteCount=counts.get(biz_id, {}).get("favoriteCount", 0),
                    commentCount=comment_counts.get(biz_id, 0),
                    card=card,
                )
            )
        return items
