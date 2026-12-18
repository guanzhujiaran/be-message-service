"""be-bilibili-crawler 只读查询服务客户端（2.67.0）。

热门抽奖榜 / 首页轮播需要「一次返回卡片数据」：be-message 在装配榜单时经
crawler 的**只读查询服务**（`query_main`，`GetLotteryDetailList`）批量取卡片
（`raw` + `extra_info`，与 `GetLotteryDetail` 的 data 同形态），使前端一次请求
即可渲染，不再各自调用 detail 域接口。

为什么走 HTTP 而不是 RPC：这里要的是「一次返回卡片数据」（榜单 / 轮播的批量取数），
只读查询服务本来就提供同形态的响应，与前端首页直连的查询服务口径完全一致，
比「发 MQ + 等 reply_to」少一跳、少一个队列消费者健康度的依赖。
（RPC 已是只读取数、服务端在 query 容器（2.70.0），取数走 RPC 同样可行，
但本场景没有理由绕到 MQ。）

弱依赖：超时 / 连接失败 / 非 0 业务码 / 解析失败一律返回空集合，调用方剔除该项
（榜单少展示），不把下游抖动放大成 500。
"""

import time
from dataclasses import dataclass

import httpx
from bili_common.rpc.lottery import (
    LotteryCard,
    LotteryCardList,
    OthersLotDynCard,
    OthersLotDynCardList,
)
from loguru import logger

from app.core.config import settings
from app.services.common.indexed import Indexed

__all__ = ["CrawlerQueryClient", "HotLotteryActiveIds", "get_crawler_query_client"]

#: crawler 抽奖卡片批量详情路由（只读查询服务）
_LOTTERY_DETAIL_LIST_PATH = "/api/v1/lottery_database/bili/GetLotteryDetailList"
#: crawler 按抓取时参与人数获取进行中抽奖卡片路由（只读查询服务）
_TOP_LOTTERY_BY_PARTICIPANTS_PATH = (
    "/api/v1/lottery_database/bili/GetTopLotteryByParticipants"
)
#: crawler 热门抽奖榜未开奖过滤用的进行中资源主键路由（只读查询服务）
_HOT_LOTTERY_ACTIVE_IDS_PATH = (
    "/api/v1/lottery_database/bili/GetHotLotteryActiveIds"
)
#: crawler 第三方抽奖动态卡片批量详情路由（只读查询服务，热门榜 site_third 口径）
_OTHERS_LOT_DYN_DETAIL_LIST_PATH = (
    "/api/v1/lottery_database/bili/GetOthersLotDynDetailList"
)
#: 单次 lottery_ids 上限（与 crawler 侧 LOTTERY_DETAIL_BATCH_LIMIT 保持一致）
_BATCH_LIMIT = 50


@dataclass(frozen=True, slots=True)
class HotLotteryActiveIds:
    """热门抽奖榜未开奖过滤所需的进行中资源主键集合。"""

    lottery_ids: frozenset[int]
    others_lot_dyn_ids: frozenset[int]

    @classmethod
    def empty(cls) -> "HotLotteryActiveIds":
        return cls(lottery_ids=frozenset(), others_lot_dyn_ids=frozenset())


class CrawlerQueryClient:
    """crawler 只读查询服务客户端（当前仅抽奖卡片批量详情）。"""

    def __init__(self) -> None:
        self._base_url = settings.crawler_query_base_url.rstrip("/")
        self._timeout = float(settings.crawler_query_timeout)

    async def get_lottery_cards(self, lottery_ids: list[int]) -> Indexed[LotteryCard]:
        """批量取抽奖卡片（弱依赖：失败返回空集合）。

        Args:
            lottery_ids: 抽奖主键（去重保序后按后端 50 上限截断）。

        Returns:
            `Indexed[LotteryCard]`（lottery_id → 卡片）；不存在的 id 不放入结果，
            调用失败 / 解析失败返回空集合。
        """
        ids = list(dict.fromkeys(int(i) for i in lottery_ids))[:_BATCH_LIMIT]
        if not ids:
            return Indexed.empty()
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.get(
                    _LOTTERY_DETAIL_LIST_PATH,
                    params={
                        "lottery_ids": ",".join(str(i) for i in ids),
                        # 与前端一致：附带时间戳防浏览器 / CDN 缓存（后端不使用该值）
                        "t": int(time.time()),
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetLotteryDetailList 调用失败（弱依赖降级）: {e}"
            )
            return Indexed.empty()

        try:
            cards = LotteryCardList.model_validate(payload.get("data") or {})
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetLotteryDetailList 响应解析失败: {e}"
            )
            return Indexed.empty()

        return Indexed.of((int(card.raw.lottery_id), card) for card in cards.items)

    async def get_others_lot_dyn_cards(
        self, dyn_ids: list[int]
    ) -> Indexed[OthersLotDynCard]:
        """批量取第三方抽奖动态卡片（弱依赖：失败返回空集合）。

        对应「本站第三方动态热门榜」（``rank_by=site_third``）：bizId 是 B 站动态
        ``dynId``，与 ``lotdata.lottery_id`` 是两个独立命名空间，不能混用
        ``GetLotteryDetailList``。

        Args:
            dyn_ids: 第三方抽奖动态 dynId（去重保序后按后端 50 上限截断）。

        Returns:
            `Indexed[OthersLotDynCard]`（dynId → 卡片）；不存在的 id 不放入结果，
            调用失败 / 解析失败返回空集合。
        """
        ids = list(dict.fromkeys(int(i) for i in dyn_ids))[:_BATCH_LIMIT]
        if not ids:
            return Indexed.empty()
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.get(
                    _OTHERS_LOT_DYN_DETAIL_LIST_PATH,
                    params={
                        "dyn_ids": ",".join(str(i) for i in ids),
                        # 与前端一致：附带时间戳防浏览器 / CDN 缓存（后端不使用该值）
                        "t": int(time.time()),
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetOthersLotDynDetailList 调用失败"
                f"（弱依赖降级）: {e}"
            )
            return Indexed.empty()

        try:
            cards = OthersLotDynCardList.model_validate(payload.get("data") or {})
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetOthersLotDynDetailList 响应解析失败: {e}"
            )
            return Indexed.empty()

        return Indexed.of((int(card.dynId), card) for card in cards.items)

    async def get_top_lottery_cards_by_participants(
        self, *, limit: int, offset: int = 0
    ) -> tuple[list[LotteryCard], int]:
        """按爬虫抓取时的参与人数分页取进行中抽奖卡片（弱依赖：失败返回空页）。

        Args:
            limit: 每页条数（crawler 侧上限 50）。
            offset: 偏移量（``(页码 - 1) * 每页条数``）。

        Returns:
            ``(当前页卡片, 符合口径的总条数)``；调用失败 / 解析失败返回 ``([], 0)``，
            调用方据此让榜单退化为空态，而不是 500。
        """
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.get(
                    _TOP_LOTTERY_BY_PARTICIPANTS_PATH,
                    params={
                        "limit": max(1, min(int(limit), _BATCH_LIMIT)),
                        "offset": max(0, int(offset)),
                        # 与前端一致：附带时间戳防浏览器 / CDN 缓存（后端不使用该值）
                        "t": int(time.time()),
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetTopLotteryByParticipants 调用失败"
                f"（弱依赖降级）: {e}"
            )
            return [], 0

        data = payload.get("data") or {}
        try:
            cards = LotteryCardList.model_validate(data)
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetTopLotteryByParticipants 响应解析失败: {e}"
            )
            return [], 0

        # total 为 crawler 侧 2.72.0 新增字段；旧版本缺失时退化为「当前页条数」
        try:
            total = int(data.get("total") or len(cards.items))
        except (TypeError, ValueError):
            total = len(cards.items)
        return cards.items, max(total, len(cards.items))

    async def get_hot_lottery_active_ids(self) -> HotLotteryActiveIds:
        """取热门抽奖榜「未开奖」过滤用的进行中资源主键（弱依赖：失败返回空集合）。

        Returns:
            ``HotLotteryActiveIds``（官方 / 预约 / 充电抽奖 lottery_id 集合 + 近 7 天
            第三方抽奖动态 dynId 集合）；调用失败 / 解析失败返回空集合，调用方据此让
            榜单退化为空态，而不是把已开奖资源放进榜单。
        """
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.get(
                    _HOT_LOTTERY_ACTIVE_IDS_PATH,
                    params={"t": int(time.time())},
                )
                resp.raise_for_status()
                payload = resp.json()
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetHotLotteryActiveIds 调用失败"
                f"（弱依赖降级）: {e}"
            )
            return HotLotteryActiveIds.empty()

        try:
            data = payload.get("data") or {}
            return HotLotteryActiveIds(
                lottery_ids=frozenset(
                    int(i) for i in (data.get("lottery_ids") or [])
                ),
                others_lot_dyn_ids=frozenset(
                    int(i) for i in (data.get("others_lot_dyn_ids") or [])
                ),
            )
        except Exception as e:
            logger.warning(
                f"[CrawlerQueryClient] GetHotLotteryActiveIds 响应解析失败: {e}"
            )
            return HotLotteryActiveIds.empty()


#: 全局单例（base_url / timeout 在进程启动时从 settings 读取）
_client = CrawlerQueryClient()


def get_crawler_query_client() -> CrawlerQueryClient:
    """获取 crawler 只读查询客户端单例。"""
    return _client
