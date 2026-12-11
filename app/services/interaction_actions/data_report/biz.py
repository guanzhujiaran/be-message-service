"""数据报告（DATA_REPORT）资源类（2.73.0）。

报告由 crawler 定时任务根据抽奖数据自动生成，**没有个人作者**：
- 存在性经 `check_data_report_exist` RPC 校验（bizId = data_report.reportId）；
- 作者维度恒为空，举报回查返回 0（系统资源，无被举报作者）；
- 其余点赞 / 收藏 / 评论 / 分享 / 举报沿用通用资源实现。
"""

from bili_common.models import InteractionBizTypeEnum
from loguru import logger

from app.models.schemas.interaction import InteractionResource
from app.services.common.indexed import Indexed, ResourceDisplay
from app.services.interaction_actions.common.generic_biz import GenericResourceBiz

__all__ = ["DataReportBiz"]


class DataReportBiz(GenericResourceBiz):
    """数据报告资源。"""

    _biz_type = InteractionBizTypeEnum.DATA_REPORT

    async def check_exists(self) -> bool:
        """经抽奖 RPC 校验 reportId 是否存在（弱依赖：失败 / 未连接视为不存在）。"""
        from app.services.infrastructure.lottery_rpc import get_lottery_rpc_client

        try:
            rid = int(self.biz_id)
        except (TypeError, ValueError):
            return False
        try:
            client = await get_lottery_rpc_client()
            return await client.data_report_exists(rid)
        except Exception:
            return False

    async def check_exists_state(self) -> bool | None:
        """三态存在性：RPC 不可用返回 ``None``，与「明确不存在」区分开。"""
        from app.services.infrastructure.lottery_rpc import get_lottery_rpc_client

        try:
            rid = int(self.biz_id)
        except (TypeError, ValueError):
            return False
        try:
            client = await get_lottery_rpc_client()
            existing = await client.get_existing_data_report_ids([rid])
        except Exception:
            return None
        if existing is None:
            return None
        return rid in existing

    async def _load_meta(self) -> tuple[str | None, str | None]:
        """取报告标题；报告无封面。"""
        detail = await self._detail_of(int(self.biz_id))
        if detail is None:
            return None, None
        return (str(detail.name) if detail.name else None, None)

    async def _load_author_mid(self) -> int | None:
        """系统生成内容，无个人作者。"""
        return None

    @staticmethod
    async def _details(report_ids: list[int]) -> Indexed[ResourceDisplay]:
        """批量取报告展示信息（内部复用，弱依赖：失败返回空集合）。"""
        from app.services.infrastructure.lottery_rpc import get_lottery_rpc_client

        try:
            client = await get_lottery_rpc_client()
            return await client.get_data_report_details(report_ids)
        except Exception as e:
            logger.warning(f"[DataReportBiz] 详情回捞失败（降级）: {report_ids} {e}")
            return Indexed.empty()

    @staticmethod
    async def _detail_of(report_id: int) -> ResourceDisplay | None:
        return (await DataReportBiz._details([report_id])).value_of(report_id)

    @classmethod
    async def batch_get_resources(
        cls, session, biz_ids, *, actor_mid=None, rpid_map=None
    ):
        """批量回捞：一次 RPC 按 reportId 装配快照（与 lottery / others_lot_dyn 对齐）。"""
        from app.utils.route_target import jump_target_for

        rpid_map = rpid_map or {}
        ids = [int(b) for b in biz_ids]
        details = await cls._details(ids)
        out: dict[int, InteractionResource] = {}
        for bid in ids:
            detail = details.value_of(bid)
            exists = detail is not None
            out[bid] = InteractionResource(
                bizType=InteractionBizTypeEnum.DATA_REPORT,
                bizId=bid,
                authorMid=None,
                exists=exists,
                interactable=exists,
                title=str(detail.name) if detail and detail.name else None,
                cover=None,
                jumpTarget=jump_target_for(
                    InteractionBizTypeEnum.DATA_REPORT, bid, rpid_map.get(bid)
                ),
            )
        return out

    async def resolve_accused(self) -> int:
        """系统生成内容没有个人作者，举报回查返回 0（未知作者）。"""
        return 0
