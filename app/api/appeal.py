"""资源申诉 HTTP 接口（D 组申诉闭环）。

统一契约：HTTP 200 + body.code；业务失败返回 `StandardResponse(code=..., msg=...)`。
管理端两个接口仅 RootUser；用户端申诉使用 RequiredUser。
"""

from fastapi import APIRouter, Query

from app.core.database import SessionDep
from app.dependencies import RequiredUser, RootUser
from app.models import StandardResponse
from app.models.enums import AppealStatusEnum
from app.models.schemas.appeal import (
    AppealItem,
    AppealListResp,
    AppealReviewReq,
    AppealSubmitReq,
)
from app.services.moderation.appeal import list_admin, list_mine, review, submit

router = APIRouter(prefix="/api/v1/audit/appeal", tags=["appeal"])


@router.post("", response_model=StandardResponse[AppealItem], summary="提交资源申诉")
async def submit_appeal(
    session: SessionDep, user: RequiredUser, req: AppealSubmitReq
) -> StandardResponse[AppealItem]:
    try:
        data = await submit(session, mid=int(user.mid), req=req)
    except ValueError as exc:
        return StandardResponse(code=400, msg=str(exc))
    return StandardResponse(data=data)


@router.get("/mine", response_model=StandardResponse[AppealListResp], summary="我的申诉")
async def my_appeals(
    session: SessionDep,
    user: RequiredUser,
    status: AppealStatusEnum | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=50),
) -> StandardResponse[AppealListResp]:
    data = await list_mine(
        session, mid=int(user.mid), status=status, offset=offset, limit=limit
    )
    return StandardResponse(data=data)


@router.get(
    "/admin/list",
    response_model=StandardResponse[AppealListResp],
    summary="管理端申诉列表（RootUser）",
)
async def admin_appeals(
    session: SessionDep,
    user: RootUser,
    status: AppealStatusEnum | None = None,
    bizType: int | None = None,
    start_ts: int | None = None,
    end_ts: int | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=50),
) -> StandardResponse[AppealListResp]:
    from bili_common.models import InteractionBizTypeEnum

    biz_type = InteractionBizTypeEnum(bizType) if bizType is not None else None
    data = await list_admin(
        session,
        status=status,
        biz_type=biz_type,
        start_ts=start_ts,
        end_ts=end_ts,
        offset=offset,
        limit=limit,
    )
    return StandardResponse(data=data)


@router.post(
    "/admin/review",
    response_model=StandardResponse[AppealItem],
    summary="管理端审核申诉（RootUser）",
)
async def admin_review(
    session: SessionDep, user: RootUser, req: AppealReviewReq
) -> StandardResponse[AppealItem]:
    try:
        data = await review(session, reviewer_mid=int(user.mid), req=req)
    except ValueError as exc:
        return StandardResponse(code=400, msg=str(exc))
    return StandardResponse(data=data)
