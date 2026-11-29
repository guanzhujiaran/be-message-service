"""多业务资源交互 schema（2.17.0 泛化，2.18.0 增加资源详情）。

收藏 / 点赞从「仅动态」泛化为「任意业务资源 bizType+bizId」后的查询态响应；
非动态资源（RPA 等）随详情经 RPC 获取一并返回。
"""

from bili_common.core.time_utils import UnixTime
from bili_common.models import InteractionBizTypeEnum
from bili_common.rpc.lottery import LotteryCard, OthersLotDynCard
from bili_common.rpc.rpa import ResourceDetail
from sqlmodel import Field, SQLModel

from app.models.schemas.base import auto_str


@auto_str
class InteractionResource(SQLModel):
    """互动目标资源的**统一表示**（2.47.0；非 DB 表）。

    各互动操作子类的 ``get_resource()`` 统一返回本模型，把具体资源
    （`TMoment` / RPC 详情等）折叠成统一字段，供基类统一做
    存在性（``exists``）/ 可互动性（``interactable``）/ 作者关系
    （``author_mid``，关注 / 黑名单校验）判断，以及 ``after_execute`` hook
    取作者 / 内容。
    """

    bizType: InteractionBizTypeEnum = Field(description="资源类型")
    bizId: str = Field(description="资源 id（字符串：动态=dynId，rpa_action=action_id，rpa_workflow=workflow_id 等）")
    authorMid: int | None = Field(
        default=None, description="资源作者 mid（未知/非动态资源可为空）"
    )
    ownerMid: int | None = Field(
        default=None,
        description="资源所有者 mid（DAC `OWNER_ONLY` 校验依据；未知时经 RPC/子类覆盖判断）",
    )
    exists: bool = Field(default=True, description="资源是否存在")
    interactable: bool = Field(
        default=True,
        description="是否可互动（如动态需 normal 未软删；收藏语义允许 auditing）",
    )
    title: str | None = Field(
        default=None, description="附加展示字段（可选，通知等使用）"
    )
    content: str | None = Field(
        default=None, description="内容摘要（可选，通知等使用）"
    )
    cover: str | None = Field(
        default=None, description="封面图（动态首图 / 资源卡封面，可选）"
    )
    jumpTarget: str | None = Field(
        default=None,
        description="后端下发的跳转目标 route:{name}?{query}（事件提醒等读取侧随资源返回；见计划书 §2.10 / §5.11）",
    )


@auto_str
class InteractionStatusItem(SQLModel):
    """某资源当前用户交互态（收藏 + 点赞 + 点踩 + 计数）。

    2.62.0（计划书 §5.20）：新增 ``isDislike``，供动态卡片渲染点踩态（匿名观众 ``mid=0`` 恒 false）。
    **点踩计数不外露**：``dislikeCount`` 仍在 ``TInteractionStat`` 内供 EdgeRank 全局降权使用，但不出参。
    """

    bizType: InteractionBizTypeEnum = Field(
        description="资源类型（InteractionBizTypeEnum 值）"
    )
    bizId: str = Field(description="资源 id（字符串）")
    isLike: bool = Field(default=False, description="当前用户是否已赞")
    isFavorite: bool = Field(default=False, description="当前用户是否已收藏")
    isDislike: bool = Field(
        default=False, description="当前用户是否已点踩（2.62.0；匿名恒 false）"
    )
    likeCount: int = Field(default=0, description="点赞数")
    favoriteCount: int = Field(default=0, description="收藏数")
    commentCount: int = Field(
        default=0, description="评论数（dynamic 时=动态统计；非动态资源无评论，恒为 0）"
    )
    repostCount: int = Field(
        default=0, description="转发数（dynamic 时=动态统计；非动态资源无转发，恒为 0）"
    )
    viewCount: int = Field(
        default=0,
        description="浏览数（dynamic 与非动态统一=TInteractionStat.viewCount）",
    )
    reportCount: int = Field(
        default=0, description="被举报次数（累计，COUNT(*)，2.40.0）"
    )
    reportPeopleCount: int = Field(
        default=0,
        description="举报人数（去重举报人，COUNT(DISTINCT reportMid)，2.40.0）",
    )
    detail: ResourceDetail | None = Field(
        default=None,
        description="资源详情（非动态资源经 RPC 获取，弱依赖可空；2.18.0）",
    )


@auto_str
class InteractionStatusResp(SQLModel):
    """批量交互态查询响应。"""

    items: list[InteractionStatusItem] = Field(
        default_factory=list, description="各资源交互态"
    )


@auto_str
class HotLotteryItem(SQLModel):
    """热门抽奖榜单单项（热度计数 + 卡片数据，2.67.0；2.71.0 支持第三方动态）。

    ``card`` 为 be-bilibili-crawler 经只读查询服务一次批量回捞的卡片，
    前端可直接 ``normalizeLotteryData`` 渲染，首页无需再调 detail 域接口：

    - ``rank_by=site`` / ``bili``：``LotteryCard``（``raw`` + ``extra_info``，
      形态与 ``GetLotteryDetail`` 的 data 一致）；
    - ``rank_by=site_third``：``OthersLotDynCard``（形态与 ``GetOthersLotDynDetail``
      的 data 一致，前端识别为 ``THIRD_PARTY``）。

    两者不会出现在同一次响应里。
    """

    bizId: str = Field(
        description="资源 id（site/bili=lottery_id，site_third=B站动态 dynId；字符串承载）"
    )
    recentViewCount: int = Field(
        default=0,
        description="统计窗口内的去重浏览人数（site / site_third；bili 口径恒 0）",
    )
    viewCount: int = Field(default=0, description="累计浏览次数（TInteractionStat）")
    likeCount: int = Field(default=0, description="累计点赞数")
    favoriteCount: int = Field(default=0, description="累计收藏数")
    commentCount: int = Field(default=0, description="评论数（评论系统实时计数）")
    card: LotteryCard | OthersLotDynCard | None = Field(
        default=None,
        description="卡片数据（site/bili=抽奖卡片 raw+extra_info，site_third=第三方动态 item；"
        "卡片缺失的项服务端已剔除，字段保留供前端防御）",
    )


@auto_str
class HotLotteryResp(SQLModel):
    """热门抽奖榜响应（2.72.0 起服务端分页）。

    ``items`` 只含**当前页**；``total`` 是符合口径的全部条数，前端据此渲染页码。
    ``site`` / ``site_third`` 的 total 为窗口内有浏览记录的资源数；``bili`` 为
    进行中且未过开奖时间的抽奖总数。卡片回捞失败（弱依赖降级）时 items 会少于
    ``pageSize``，但 total 仍按库内口径返回。
    """

    items: list[HotLotteryItem] = Field(
        default_factory=list,
        description="当前页热门榜（site / site_third 按窗口内浏览人数，bili 按抓取时参与人数降序）",
    )
    total: int = Field(default=0, description="符合口径的全部条数（分页总数）")
    page: int = Field(default=1, description="当前页码（从 1 开始）")
    pageSize: int = Field(default=10, description="每页条数")
    windowDays: int = Field(description="浏览记录统计窗口（天）")
    generatedAt: UnixTime = Field(description="榜单生成时间（Unix 秒）")


__all__ = [
    "HotLotteryItem",
    "HotLotteryResp",
    "InteractionResource",
    "InteractionStatusItem",
    "InteractionStatusResp",
]
