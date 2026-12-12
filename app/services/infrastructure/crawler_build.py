"""crawler 构建配置客户端（管理端代理用，2.73.0）。

前端构建期的 `PRERENDER_API_TARGET` 与 LLM 配置一样保存在 crawler 的
`RUNTIME_DIR/prerender_config.json`；crawler 的 `/prerender/*` 没有鉴权、
不在网关白名单内，统一由 be-message 的 `AdminUser` 路由代理。

无缓存：管理页保存后立即让下一次构建读到新值。
"""

from __future__ import annotations

import httpx
from loguru import logger
from pydantic import BaseModel, Field

from app.core.config import settings

__all__ = [
    "CrawlerBuildClient",
    "CrawlerBuildError",
    "PrerenderConfig",
    "get_crawler_build_client",
]

_PRERENDER_PATH = "/prerender/config"


class CrawlerBuildError(RuntimeError):
    """crawler 构建配置接口不可达 / 返回非法内容。"""


class PrerenderConfig(BaseModel):
    """前端预渲染 API 目标（与 crawler 侧 `PrerenderConfig` 同契约）。"""

    api_target: str = Field(default="", description="http(s) URL，空串使用构建默认值")


class CrawlerBuildClient:
    """crawler 写服务（默认 23333）的构建配置 HTTP 客户端。"""

    def __init__(self) -> None:
        self._base_url = settings.crawler_base_url.rstrip("/")
        self._timeout = float(settings.crawler_admin_timeout)

    async def _request(self, method: str, *, json_body: object | None = None) -> object:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                resp = await client.request(method, _PRERENDER_PATH, json=json_body)
        except httpx.HTTPError as e:
            reason = str(e) or e.__class__.__name__
            logger.warning(f"[crawler_build] 接口不可达（{method} {_PRERENDER_PATH}）：{reason}")
            raise CrawlerBuildError(f"crawler 不可达：{reason}") from e
        if resp.status_code >= 400:
            detail = (resp.text or "").strip()[:600]
            logger.warning(
                f"[crawler_build] 接口返回错误（{method} {_PRERENDER_PATH} "
                f"status={resp.status_code}）：{detail}"
            )
            raise CrawlerBuildError(f"crawler 返回 {resp.status_code}：{detail}")
        try:
            return resp.json()
        except ValueError as e:
            raise CrawlerBuildError("crawler 返回内容不是合法 JSON") from e

    async def get_prerender_config(self) -> PrerenderConfig:
        data = await self._request("GET")
        if not isinstance(data, dict):
            raise CrawlerBuildError("预渲染配置响应格式非法（期望对象）")
        return PrerenderConfig.model_validate(data)

    async def save_prerender_config(self, api_target: str) -> PrerenderConfig:
        data = await self._request("PUT", json_body={"api_target": api_target})
        if not isinstance(data, dict):
            raise CrawlerBuildError("预渲染配置响应格式非法（期望对象）")
        return PrerenderConfig.model_validate(data)


_client = CrawlerBuildClient()


def get_crawler_build_client() -> CrawlerBuildClient:
    """获取 crawler 构建配置客户端单例。"""
    return _client
