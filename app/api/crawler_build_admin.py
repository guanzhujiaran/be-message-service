"""管理端：crawler 构建配置（`/api/v1/crawler/admin/build`，2.73.0）。

目前只有一项：前端 `nuxt generate` 阶段的 SSR 取数目标 `api_target`。
它与 LLM 配置一样保存在 crawler 的 `RUNTIME_DIR/prerender_config.json`，
由本服务提供 `AdminUser` 鉴权代理（crawler 侧接口不对公网开放）。

构建脚本从同一份 JSON 读取该值写入 `.env.prod`，因此后台改完无需改代码、
下次构建即生效。
"""

from bili_common.models import ResponseCode
from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.dependencies import AdminUser
from app.models import StandardResponse
from app.services.infrastructure.crawler_build import (
    CrawlerBuildError,
    get_crawler_build_client,
)

router = APIRouter(prefix="/api/v1/crawler/admin/build", tags=["crawler-build-admin"])


class PrerenderConfigResp(BaseModel):
    """前端预渲染配置回显。"""

    api_target: str = Field(default="", description="http(s) URL，空串表示构建默认值")


class PrerenderConfigReq(BaseModel):
    """保存前端预渲染配置。"""

    api_target: str = Field(default="", description="http(s) URL，空串表示构建默认值")


@router.get(
    "/prerender",
    response_model=StandardResponse[PrerenderConfigResp],
    summary="读取前端预渲染 API 目标",
)
async def get_prerender_config(user: AdminUser) -> StandardResponse[PrerenderConfigResp]:
    try:
        data = await get_crawler_build_client().get_prerender_config()
    except CrawlerBuildError as e:
        return StandardResponse(code=int(ResponseCode.NETWORK_ERROR), msg=str(e))
    return StandardResponse(data=PrerenderConfigResp(api_target=data.api_target))


@router.put(
    "/prerender",
    response_model=StandardResponse[PrerenderConfigResp],
    summary="保存前端预渲染 API 目标",
)
async def save_prerender_config(
    payload: PrerenderConfigReq,
    user: AdminUser,
) -> StandardResponse[PrerenderConfigResp]:
    try:
        data = await get_crawler_build_client().save_prerender_config(
            payload.api_target.strip()
        )
    except CrawlerBuildError as e:
        return StandardResponse(code=int(ResponseCode.NETWORK_ERROR), msg=str(e))
    return StandardResponse(data=PrerenderConfigResp(api_target=data.api_target))
