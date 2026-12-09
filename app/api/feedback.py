"""用户反馈（全站统一）接口。

- ``POST /submit``：提交反馈（登录 / 未登录均可），落库 + 弱依赖站外推送站长；
- ``POST /list``：查询当前用户自己的反馈；
- ``POST /admin/*``：管理端跨提交者（含游客）的列表 / 详情 / 补录 / 更新 / 批量删除，
  由 ``MsgAdminUser`` 守卫（root 或 msg_admin 管理员）。

原 RPA-Browser ``/browser/feedback/*`` 与 ``/api/admin/rpa/feedback/*`` 已下线，
所有反馈统一由本服务管理。
"""

from fastapi import APIRouter

from app.core.database import SessionDep
from app.dependencies import MsgAdminUser, OptionalUser, RequiredUser
from app.models import StandardResponse
from app.models.schemas.feedback import (
    FeedbackAdminCreateRequest,
    FeedbackAdminDeleteRequest,
    FeedbackAdminDeleteResp,
    FeedbackAdminGetRequest,
    FeedbackAdminListRequest,
    FeedbackAdminListResp,
    FeedbackAdminUpdateRequest,
    FeedbackListRequest,
    FeedbackListResp,
    FeedbackSubmitRequest,
    FeedbackSubmitResp,
)
from app.services.feedback import FeedbackService, create_feedback

router = APIRouter(prefix="/api/v1/message/feedback", tags=["feedback"])


@router.post("/submit", response_model=StandardResponse[FeedbackSubmitResp], summary="提交报错 / 反馈")
async def submit_feedback(
    request: FeedbackSubmitRequest,
    user: OptionalUser,
    session: SessionDep,
) -> StandardResponse[FeedbackSubmitResp]:
    """提交一条报错 / 反馈（登录 / 未登录均可）。

    把出错现场（分类、标题、描述 + 关联动作/工作流/运行/浏览器、错误摘要/详情、
    页面 URL 等上下文）落库，并按站长全局推送配置做**站外**推送。
    推送为弱依赖（失败不阻塞提交），``notified=false`` 表示已落库但未发出推送。
    """
    row, notified = await create_feedback(session, user, request)
    return StandardResponse(
        data=FeedbackSubmitResp(
            report_id=row.report_id,
            mid=str(row.mid) if row.mid is not None else None,
            uname=row.uname,
            created_at=row.created_at,
            notified=notified,
        )
    )


@router.post("/list", response_model=StandardResponse[FeedbackListResp], summary="查询自己的反馈列表")
async def list_my_feedback(
    request: FeedbackListRequest,
    user: RequiredUser,
    session: SessionDep,
) -> StandardResponse[FeedbackListResp]:
    """查询当前用户自己提交的反馈列表（分页，按时间倒序）。"""
    data = await FeedbackService.list_mine(session, int(user.mid), request)
    return StandardResponse(data=data)


@router.post(
    "/admin/list",
    response_model=StandardResponse[FeedbackAdminListResp],
    summary="获取全量反馈列表（管理端）",
)
async def list_feedbacks_admin(
    request: FeedbackAdminListRequest,
    admin: MsgAdminUser,
    session: SessionDep,
) -> StandardResponse[FeedbackAdminListResp]:
    """跨提交者分页列出全部反馈（最新在前），支持状态 / 分类 / 提交者 / 关键词筛选。"""
    skip = (request.page - 1) * request.per_page
    total = await FeedbackService.count(session, request)
    rows = await FeedbackService.list(session, request, skip, request.per_page)
    return StandardResponse(
        data=FeedbackAdminListResp(
            page=request.page,
            per_page=request.per_page,
            total=total,
            items=[FeedbackService.to_item(row) for row in rows],
        )
    )


@router.post(
    "/admin/get",
    response_model=StandardResponse,
    summary="获取单条反馈详情（管理端）",
)
async def get_feedback_admin(
    request: FeedbackAdminGetRequest,
    admin: MsgAdminUser,
    session: SessionDep,
) -> StandardResponse:
    """按 report_id 查看任意反馈详情（不做提交者归属校验）。"""
    row = await FeedbackService.get_by_report_id(session, request.report_id)
    if row is None:
        return StandardResponse(code=404, msg="反馈不存在")
    return StandardResponse(data=FeedbackService.to_item(row))


@router.post(
    "/admin/create",
    response_model=StandardResponse,
    summary="新增一条反馈（管理端补录）",
)
async def create_feedback_admin(
    request: FeedbackAdminCreateRequest,
    admin: MsgAdminUser,
    session: SessionDep,
) -> StandardResponse:
    """管理端手工补录一条反馈（用于用户通过其它渠道反馈、需落库留痕的场景）。"""
    row = await FeedbackService.create(session, request)
    return StandardResponse(data=FeedbackService.to_item(row), msg="反馈已创建")


@router.post(
    "/admin/update",
    response_model=StandardResponse,
    summary="更新一条反馈（管理端）",
)
async def update_feedback_admin(
    request: FeedbackAdminUpdateRequest,
    admin: MsgAdminUser,
    session: SessionDep,
) -> StandardResponse:
    """更新任意反馈（未传字段保持不变）。

    ``status`` 置为 ``resolved`` / ``ignored`` 时自动记录处理人与处理时间，
    并弱依赖站内通知提交者。
    """
    row = await FeedbackService.update(session, request, int(admin.mid))
    if row is None:
        return StandardResponse(code=404, msg="反馈不存在")
    return StandardResponse(data=FeedbackService.to_item(row), msg="反馈已更新")


@router.post(
    "/admin/delete",
    response_model=StandardResponse[FeedbackAdminDeleteResp],
    summary="删除反馈（管理端，支持批量）",
)
async def delete_feedback_admin(
    request: FeedbackAdminDeleteRequest,
    admin: MsgAdminUser,
    session: SessionDep,
) -> StandardResponse[FeedbackAdminDeleteResp]:
    """按 report_id 列表删除反馈（单条 / 勾选批量共用）。"""
    deleted = await FeedbackService.delete_many(session, request.report_ids)
    if deleted == 0:
        return StandardResponse(code=404, msg="反馈不存在")
    return StandardResponse(
        data=FeedbackAdminDeleteResp(
            deleted=deleted, report_ids=request.report_ids
        ),
        msg=f"已删除 {deleted} 条反馈",
    )


__all__ = ["router"]
