"""用户反馈服务（全站统一）。

所有反馈入口（首页 / 抽奖数据页「反馈bug」、RPA「反馈问题」、MCP 上报等）
统一落 ``TUserFeedback`` 表；提交后弱依赖站外推送站长（全局推送配置），
推送失败只告警，不阻塞提交。

管理端提供跨提交者（含游客）的列表 / 详情 / 补录 / 更新 / 批量删除；
处理状态由 pending 变为 resolved / ignored 时，弱依赖站内通知提交者。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime

from loguru import logger
from sqlalchemy import ColumnElement, func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.db.feedback_tbl import TUserFeedback
from app.models.enums import NotifyLevelEnum
from app.models.push import PushMessagePayload
from app.models.schemas.feedback import (
    FeedbackAdminCreateRequest,
    FeedbackAdminItem,
    FeedbackAdminListRequest,
    FeedbackAdminUpdateRequest,
    FeedbackContext,
    FeedbackItem,
    FeedbackListRequest,
    FeedbackListResp,
    FeedbackStatus,
    FeedbackSubmitRequest,
)
from app.services.message.external.push import PushMessageService
from app.services.message.external.push_helper import merge_config
from app.services.message.insite.notify import NotifyService

# 推送正文里错误详情的截断阈值（完整内容看库，通知不宜过长）
_NOTIFY_DETAIL_MAX_CHARS = 2000

# 反馈处理结果站内通知的跳转地址（用户侧反馈页）
_FEEDBACK_JUMP_URL = "/app/rpa-browser/feedback"


def build_context(request: FeedbackSubmitRequest) -> FeedbackContext:
    """把请求里扁平的可选上下文字段合并进 ``FeedbackContext``。"""
    return FeedbackContext(
        source=request.source,
        action_id=request.action_id,
        workflow_id=request.workflow_id,
        run_id=request.run_id,
        browser_id=request.browser_id,
        error_message=request.error_message,
        error_detail=request.error_detail,
        page_url=request.page_url,
        extra=request.extra,
    )


def _report_notify_content(row: TUserFeedback) -> str:
    """组装站外推送的正文。"""
    context = FeedbackContext()
    if row.context:
        try:
            context = FeedbackContext.model_validate_json(row.context)
        except Exception:
            context = FeedbackContext()

    if row.mid is None:
        submitter = "未登录用户"
    elif row.uname:
        submitter = f"{row.uname}（mid={row.mid}）"
    else:
        submitter = f"mid={row.mid}"
    lines = [
        f"分类：{row.category}",
        f"标题：{row.title}",
        f"提交者：{submitter}",
    ]
    if row.contact:
        lines.append(f"联系方式：{row.contact}")
    field_labels = (
        ("关联动作", context.action_id),
        ("关联工作流", context.workflow_id),
        ("关联运行", context.run_id),
        ("关联浏览器", context.browser_id),
        ("页面", context.page_url),
    )
    for label, value in field_labels:
        if value is not None:
            lines.append(f"{label}：{value}")
    if context.error_message:
        lines.append(f"错误摘要：{context.error_message}")
    if context.error_detail:
        detail = context.error_detail
        if len(detail) > _NOTIFY_DETAIL_MAX_CHARS:
            detail = detail[:_NOTIFY_DETAIL_MAX_CHARS] + "…（完整内容见库）"
        lines.append(f"错误详情：{detail}")
    lines.append(f"描述：{row.description}")
    return "\n".join(lines)


async def notify_owner(row: TUserFeedback) -> bool:
    """弱依赖**站外**推送站长（全局推送配置），返回是否成功发出。

    渠道由 be-message 的全局 ``MESSAGE_CONFIG`` 决定，未配置则跳过。
    任何失败只告警，绝不向上抛、不影响提交。
    """
    content = _report_notify_content(row)
    title = "用户报错反馈" if row.category == "bug" else "用户反馈"
    try:
        merged = merge_config(
            PushMessagePayload(
                title=title,
                content=content,
                push_type="text",
                config=None,
            )
        )
        sent = await PushMessageService(merged, push_type="text").send(title, content)
        return bool(sent)
    except Exception as exc:
        logger.warning(f"[Feedback] 站外推送异常: report_id={row.report_id}, error={exc}")
        return False


async def _persist(
    session: AsyncSession,
    auth,
    request: FeedbackSubmitRequest,
) -> TUserFeedback:
    """把一条反馈写入 ``TUserFeedback``（不触发推送）。"""
    row = TUserFeedback(
        report_id=uuid.uuid4().hex,
        mid=int(auth.mid) if auth else None,
        uname=(auth.uname or auth.user_name) if auth else None,
        contact=request.contact,
        category=request.category.value,
        title=request.title,
        description=request.description,
        context=json.dumps(
            build_context(request).model_dump(exclude_none=True), ensure_ascii=False
        ),
        status=FeedbackStatus.pending.value,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def create_feedback(
    session: AsyncSession,
    auth,
    request: FeedbackSubmitRequest,
) -> tuple[TUserFeedback, bool]:
    """落库一条反馈并弱依赖推送站长。

    Args:
        session: 数据库会话
        auth: 登录态信息；游客提交为 ``None``（mid / uname 均为空）
        request: 反馈内容

    Returns:
        (落库记录, 是否已推送站长)
    """
    row = await _persist(session, auth, request)
    notified = await notify_owner(row)
    return row, notified


async def persist_generic_feedback(
    session: AsyncSession,
    auth,
    *,
    content: str,
    contact: str | None = None,
    source: str | None = None,
) -> TUserFeedback:
    """通用「反馈bug」弹窗的落库入口（content → 标题 + 描述）。

    推送仍由调用方按既有「用户反馈|来源」标题格式发送，这里只负责统一落库。
    """
    source_text = (source or "").strip()
    title = f"用户反馈|{source_text}" if source_text else "用户反馈"
    request = FeedbackSubmitRequest(
        category="other",
        title=title[:256],
        description=content.strip(),
        contact=contact,
        source=source_text or "web",
    )
    return await _persist(session, auth, request)


def _context_json(context: FeedbackContext | None) -> str:
    return json.dumps(
        (context or FeedbackContext()).model_dump(exclude_none=True),
        ensure_ascii=False,
    )


class FeedbackService:
    """用户侧 / 管理端反馈数据访问。"""

    # ==================== 用户侧 ====================

    @staticmethod
    async def list_mine(
        session: AsyncSession, mid: int, request: FeedbackListRequest
    ) -> FeedbackListResp:
        """查询当前用户自己的反馈（按时间倒序，分页）。"""
        total = (
            await session.exec(
                select(func.count(TUserFeedback.id)).where(TUserFeedback.mid == mid)
            )
        ).one()
        offset = (request.page - 1) * request.per_page
        rows = (
            await session.exec(
                select(TUserFeedback)
                .where(TUserFeedback.mid == mid)
                .order_by(TUserFeedback.created_at.desc())
                .offset(offset)
                .limit(request.per_page)
            )
        ).all()
        return FeedbackListResp(
            items=[FeedbackService.to_user_item(row) for row in rows],
            total=int(total or 0),
            page=request.page,
            per_page=request.per_page,
        )

    @staticmethod
    def to_user_item(row: TUserFeedback) -> FeedbackItem:
        """ORM 行 → 用户侧展示项。"""
        return FeedbackItem(
            report_id=row.report_id,
            category=row.category,
            title=row.title,
            description=row.description,
            context=FeedbackService._parse_context(row.context),
            status=row.status,
            created_at=row.created_at,
        )

    # ==================== 管理端 ====================

    @staticmethod
    def _filters(request: FeedbackAdminListRequest) -> list[ColumnElement[bool]]:
        """按请求组装 WHERE 条件（空值不参与过滤）。"""
        conditions: list[ColumnElement[bool]] = []
        if request.mid is not None:
            conditions.append(TUserFeedback.mid == int(request.mid))
        if request.status is not None:
            conditions.append(TUserFeedback.status == request.status.value)
        if request.category is not None:
            conditions.append(TUserFeedback.category == request.category.value)
        if request.uname:
            conditions.append(TUserFeedback.uname.like(f"%{request.uname}%"))
        if request.keyword:
            pattern = f"%{request.keyword}%"
            conditions.append(
                or_(
                    TUserFeedback.title.like(pattern),
                    TUserFeedback.description.like(pattern),
                    TUserFeedback.contact.like(pattern),
                )
            )
        return conditions

    @staticmethod
    async def count(session: AsyncSession, request: FeedbackAdminListRequest) -> int:
        """统计符合条件的反馈条数。"""
        stmt = select(func.count(TUserFeedback.id))
        for condition in FeedbackService._filters(request):
            stmt = stmt.where(condition)
        return int((await session.exec(stmt)).one() or 0)

    @staticmethod
    async def list(
        session: AsyncSession,
        request: FeedbackAdminListRequest,
        skip: int,
        limit: int,
    ) -> list[TUserFeedback]:
        """分页查询反馈（最新在前）。"""
        stmt = select(TUserFeedback)
        for condition in FeedbackService._filters(request):
            stmt = stmt.where(condition)
        stmt = (
            stmt.order_by(TUserFeedback.created_at.desc()).offset(skip).limit(limit)
        )
        return list((await session.exec(stmt)).all())

    @staticmethod
    async def get_by_report_id(
        session: AsyncSession, report_id: str
    ) -> TUserFeedback | None:
        """按业务主键 ``report_id`` 查询单条反馈。"""
        stmt = select(TUserFeedback).where(TUserFeedback.report_id == report_id)
        return (await session.exec(stmt)).first()

    @staticmethod
    async def create(
        session: AsyncSession, request: FeedbackAdminCreateRequest
    ) -> TUserFeedback:
        """管理端手工补录一条反馈。"""
        row = TUserFeedback(
            report_id=uuid.uuid4().hex,
            mid=int(request.mid) if request.mid else None,
            uname=request.uname,
            contact=request.contact,
            category=request.category.value,
            title=request.title,
            description=request.description,
            context=_context_json(request.context),
            status=request.status.value,
            admin_remark=request.admin_remark,
        )
        if request.status != FeedbackStatus.pending:
            row.handled_at = datetime.now()
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row

    @staticmethod
    async def update(
        session: AsyncSession,
        request: FeedbackAdminUpdateRequest,
        admin_mid: int,
    ) -> TUserFeedback | None:
        """更新一条反馈，未显式传入的字段保持不变。

        状态由 pending 变为 resolved / ignored（或其他处理态之间的切换）时，
        给提交者发站内通知（弱依赖）。
        """
        row = await FeedbackService.get_by_report_id(session, request.report_id)
        if row is None:
            return None

        prev_status = row.status
        fields_set = request.model_fields_set
        if request.category is not None:
            row.category = request.category.value
        if request.title is not None:
            row.title = request.title
        if request.description is not None:
            row.description = request.description
        # mid / uname / contact 允许显式置空（传 null 表示清空），故按字段是否传入判断
        if "mid" in fields_set:
            row.mid = int(request.mid) if request.mid else None
        if "uname" in fields_set:
            row.uname = request.uname
        if "contact" in fields_set:
            row.contact = request.contact
        if request.admin_remark is not None:
            row.admin_remark = request.admin_remark
        if request.context is not None:
            row.context = json.dumps(
                request.context.model_dump(exclude_none=True), ensure_ascii=False
            )
        if request.status is not None:
            row.status = request.status.value
            if request.status != FeedbackStatus.pending:
                row.handled_by = admin_mid
                row.handled_at = datetime.now()

        session.add(row)
        await session.commit()
        await session.refresh(row)

        # 弱依赖：处理状态变更通知提交者（游客反馈无 mid，跳过）
        if row.mid and row.status != prev_status and row.status != FeedbackStatus.pending.value:
            status_label = (
                "已处理"
                if row.status == FeedbackStatus.resolved.value
                else "已忽略"
                if row.status == FeedbackStatus.ignored.value
                else row.status
            )
            detail_lines = [f"反馈标题：{row.title}", f"处理状态：{status_label}"]
            if row.admin_remark:
                detail_lines.append(f"处理说明：{row.admin_remark}")
            try:
                await NotifyService.send_to_user(
                    mid=int(row.mid),
                    title="反馈处理结果",
                    content="\n".join(detail_lines),
                    level=NotifyLevelEnum.NORMAL,
                    jump_url=_FEEDBACK_JUMP_URL,
                    creator_mid=admin_mid,
                )
            except Exception as exc:
                logger.warning(
                    f"[Feedback] 处理结果站内通知失败: report_id={row.report_id}, error={exc}"
                )
        return row

    @staticmethod
    async def delete_many(session: AsyncSession, report_ids: list[str]) -> int:
        """批量删除反馈，返回实际删除条数。"""
        stmt = select(TUserFeedback).where(
            TUserFeedback.report_id.in_(report_ids)  # type: ignore[attr-defined]
        )
        rows = list((await session.exec(stmt)).all())
        for row in rows:
            await session.delete(row)
        if rows:
            await session.commit()
        return len(rows)

    @staticmethod
    def _parse_context(raw: str | None) -> FeedbackContext | None:
        if not raw:
            return None
        try:
            return FeedbackContext.model_validate_json(raw)
        except Exception:
            return None

    @staticmethod
    def to_item(row: TUserFeedback) -> FeedbackAdminItem:
        """ORM 模型 → 管理端列表 / 详情项（context 解析成结构化对象）。"""
        return FeedbackAdminItem(
            id=row.id or 0,
            report_id=row.report_id,
            mid=str(row.mid) if row.mid is not None else None,
            uname=row.uname,
            contact=row.contact,
            category=row.category,
            title=row.title,
            description=row.description,
            context=FeedbackService._parse_context(row.context),
            status=row.status,
            admin_remark=row.admin_remark or "",
            handled_by=row.handled_by,
            handled_at=row.handled_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


__all__ = [
    "FeedbackService",
    "build_context",
    "create_feedback",
    "notify_owner",
    "persist_generic_feedback",
]
