"""用户资料（昵称 / 个性签名）审核接口（2.72.0）。

资料是**先发后审**：用户改资料即时生效并落 `NORMAL` 单据，管理端只做事后处置。
因此本路由不提供「待审队列」，只提供：

- ``GET  /list``     + ``/statistics``：管理端按状态查看资料单据（RootUser）；
- 处置 / 恢复统一走通用审核接口 ``POST /api/v1/audit/approve|reject``
  （``bizType=user_profile``，``bizId=单据 pk``，见 `app/api/audit.py`），
  避免在专用路由里重复实现一套状态迁移。
"""

from fastapi import APIRouter, Query

from app.core.database import SessionDep
from app.dependencies import RootUser
from app.models import StandardResponse
from app.models.enums import ResourceAuditStatusEnum
from app.models.schemas.audit import AuditStatisticsResp
from app.models.schemas.user_profile_audit import UserProfileAuditListResp
from app.services.user.profile_audit import UserProfileAuditService

router = APIRouter(prefix="/api/v1/user/profile/audit", tags=["user-profile-audit"])


@router.get(
    "/list",
    response_model=StandardResponse[UserProfileAuditListResp],
    summary="资料审核列表（昵称 / 签名，先发后审）",
)
async def user_profile_audit_list(
    session: SessionDep,
    user: RootUser,
    auditStatus: ResourceAuditStatusEnum | None = Query(
        default=None,
        description="审核状态筛选：normal（已通过，默认全部）/rejected/hidden",
    ),
    page_num: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
) -> StandardResponse[UserProfileAuditListResp]:
    data = await UserProfileAuditService.list_queue(
        session,
        audit_status=auditStatus,
        page_num=page_num,
        page_size=page_size,
    )
    return StandardResponse(data=data)


@router.get(
    "/statistics",
    response_model=StandardResponse[AuditStatisticsResp],
    response_model_exclude_none=True,
    summary="资料审核统计（按审核状态）",
)
async def user_profile_audit_statistics(
    session: SessionDep,
    user: RootUser,
) -> StandardResponse[AuditStatisticsResp]:
    data = await UserProfileAuditService.statistics(session)
    return StandardResponse(data=data)


__all__ = ["router"]
