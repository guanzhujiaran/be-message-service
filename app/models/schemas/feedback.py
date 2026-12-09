"""用户反馈（全站统一）请求 / 响应模型。

所有反馈入口共用同一套契约：

- 提交：``category/title/description`` 必填，其余上下文可选（游客可留 ``contact``）；
- 用户列表：按 mid 归属分页查询；
- 管理端：跨提交者（含游客）列表 / 详情 / 补录 / 更新 / 批量删除。

时间字段统一使用 ``bili_common`` 的 ``OptionalUnixTime``：出参为秒级 int 时间戳。
"""

from bili_common.core.time_utils import OptionalUnixTime
from bili_common.models import StrEnumAutoDoc
from pydantic import field_validator
from sqlmodel import Field, SQLModel


def _validate_mid_str(value: str | None) -> str | None:
    """管理端 mid 入参统一为数字字符串（前端不传超长 int），服务端再转 int。"""
    if value is None or value == "":
        return None
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError("mid 必须为数字字符串")
    return text


class FeedbackCategory(StrEnumAutoDoc):
    """反馈分类"""

    bug = "bug"  # 缺陷 / 报错
    suggestion = "suggestion"  # 改进建议
    other = "other"  # 其他


class FeedbackStatus(StrEnumAutoDoc):
    """反馈处理状态（管理端维护）"""

    pending = "pending"  # 待处理
    resolved = "resolved"  # 已处理
    ignored = "ignored"  # 已忽略


class FeedbackContext(SQLModel):
    """报错上下文（落库时序列化为 JSON 存 ``context`` 文本列）"""

    source: str | None = Field(default=None, description="来源标记：mcp / web")
    action_id: int | str | None = Field(default=None, description="相关动作 id")
    workflow_id: int | str | None = Field(default=None, description="相关工作流 id")
    run_id: str | None = Field(default=None, description="相关运行记录 id")
    browser_id: int | str | None = Field(default=None, description="相关浏览器 id")
    error_message: str | None = Field(default=None, description="错误摘要")
    error_detail: str | None = Field(default=None, description="错误详情 / 堆栈")
    page_url: str | None = Field(default=None, description="出错时页面 URL")
    extra: str | None = Field(
        default=None, description="其他补充信息（自由文本 / JSON）"
    )


class FeedbackSubmitRequest(SQLModel):
    """提交报错 / 反馈的请求模型"""

    category: FeedbackCategory = Field(
        default=FeedbackCategory.bug,
        description="分类：bug(缺陷/报错) / suggestion(改进建议) / other(其他)",
    )
    title: str = Field(..., min_length=1, max_length=256, description="简短标题")
    description: str = Field(
        ..., min_length=1, description="详细描述：错误现象、期望行为、复现步骤等"
    )

    # 未登录用户留联系方式，便于服主回访（登录用户可选填）
    contact: str | None = Field(
        default=None,
        max_length=256,
        description="联系方式（邮箱 / QQ 等）：未登录提交时建议填写，便于回访",
    )

    # 可选上下文：服务层合并进 context JSON，便于定位问题
    source: str | None = Field(
        default=None, max_length=32, description="来源标记：mcp / web"
    )
    action_id: int | str | None = Field(default=None, description="相关动作 id")
    workflow_id: int | str | None = Field(default=None, description="相关工作流 id")
    run_id: str | None = Field(
        default=None, max_length=64, description="相关运行记录 id"
    )
    browser_id: int | str | None = Field(default=None, description="相关浏览器 id")
    error_message: str | None = Field(default=None, description="错误摘要")
    error_detail: str | None = Field(
        default=None, description="错误详情 / 堆栈 / 失败步骤"
    )
    page_url: str | None = Field(default=None, description="出错时页面 URL")
    extra: str | None = Field(
        default=None, description="其他补充信息（自由文本 / JSON 字符串）"
    )


class FeedbackListRequest(SQLModel):
    """查询当前用户反馈列表的请求模型（分页）"""

    page: int = Field(default=1, ge=1, description="页码，从 1 开始")
    per_page: int = Field(default=10, ge=1, le=100, description="每页条数")


class FeedbackItem(SQLModel):
    """单条反馈展示模型（用户侧）"""

    report_id: str = Field(description="报告唯一标识")
    category: str = Field(description="分类：bug / suggestion / other")
    title: str = Field(description="简短标题")
    description: str = Field(description="详细描述")
    context: FeedbackContext | None = Field(default=None, description="错误上下文")
    status: str = Field(description="处理状态：pending / resolved / ignored")
    created_at: OptionalUnixTime = Field(
        default=None, description="提交时间（秒级时间戳）"
    )


class FeedbackSubmitResp(SQLModel):
    """提交反馈的响应模型"""

    report_id: str = Field(description="报告唯一标识")
    mid: str | None = Field(
        default=None, description="提交者 mid（服务端回填；未登录提交为 null）"
    )
    uname: str | None = Field(default=None, description="提交者昵称快照")
    created_at: OptionalUnixTime = Field(
        default=None, description="提交时间（秒级时间戳）"
    )
    notified: bool = Field(
        default=False, description="是否已实时推送服主（推送为弱依赖，失败不阻塞提交）"
    )


class FeedbackListResp(SQLModel):
    """反馈列表响应模型（分页）"""

    items: list[FeedbackItem] = Field(default_factory=list, description="反馈列表")
    total: int = Field(default=0, description="总条数")
    page: int = Field(default=1, description="页码")
    per_page: int = Field(default=10, description="每页条数")


class FeedbackAdminListRequest(SQLModel):
    """管理端反馈列表请求（全量，不分提交者）"""

    page: int = Field(default=1, ge=1, description="页码，从 1 开始")
    per_page: int = Field(default=20, ge=1, le=100, description="每页条数")
    mid: str | None = Field(
        default=None, description="按提交者 mid 精确筛选（数字字符串）"
    )
    status: FeedbackStatus | None = Field(default=None, description="按处理状态筛选")
    category: FeedbackCategory | None = Field(default=None, description="按分类筛选")
    keyword: str | None = Field(
        default=None, description="关键词：模糊匹配标题 / 描述 / 联系方式"
    )
    uname: str | None = Field(default=None, description="按提交者昵称模糊筛选")

    @field_validator("mid")
    @classmethod
    def _valid_mid(cls, value: str | None) -> str | None:
        return _validate_mid_str(value)


class FeedbackAdminItem(SQLModel):
    """单条反馈展示模型（管理端，全字段）"""

    id: int = Field(description="数据库主键")
    report_id: str = Field(description="报告唯一标识")
    mid: str | None = Field(
        default=None, description="提交者 mid（游客为 null，字符串形式）"
    )
    uname: str | None = Field(default=None, description="提交者昵称快照")
    contact: str | None = Field(default=None, description="联系方式")
    category: str = Field(description="分类：bug / suggestion / other")
    title: str = Field(description="简短标题")
    description: str = Field(description="详细描述")
    context: FeedbackContext | None = Field(default=None, description="错误上下文")
    status: str = Field(description="处理状态：pending / resolved / ignored")
    admin_remark: str = Field(default="", description="管理端处理备注")
    handled_by: int | None = Field(default=None, description="处理人 mid")
    handled_at: OptionalUnixTime = Field(
        default=None, description="处理时间（秒级时间戳）"
    )
    created_at: OptionalUnixTime = Field(
        default=None, description="提交时间（秒级时间戳）"
    )
    updated_at: OptionalUnixTime = Field(
        default=None, description="最近更新时间（秒级时间戳）"
    )


class FeedbackAdminListResp(SQLModel):
    """管理端反馈列表响应（与前端既有分页契约一致）"""

    page: int = Field(default=1, description="页码")
    per_page: int = Field(default=20, description="每页条数")
    total: int = Field(default=0, description="总条数")
    items: list[FeedbackAdminItem] = Field(
        default_factory=list, description="反馈列表"
    )


class FeedbackAdminCreateRequest(SQLModel):
    """管理端手工补录一条反馈"""

    category: FeedbackCategory = Field(
        default=FeedbackCategory.bug, description="分类"
    )
    title: str = Field(..., min_length=1, max_length=256, description="简短标题")
    description: str = Field(..., min_length=1, description="详细描述")
    mid: str | None = Field(
        default=None, description="提交者 mid（游客留空，数字字符串）"
    )
    uname: str | None = Field(default=None, max_length=128, description="提交者昵称")
    contact: str | None = Field(default=None, max_length=256, description="联系方式")
    status: FeedbackStatus = Field(
        default=FeedbackStatus.pending, description="处理状态"
    )
    admin_remark: str = Field(default="", description="处理备注")
    context: FeedbackContext | None = Field(default=None, description="报错上下文")

    @field_validator("mid")
    @classmethod
    def _valid_mid(cls, value: str | None) -> str | None:
        return _validate_mid_str(value)


class FeedbackAdminUpdateRequest(SQLModel):
    """管理端更新一条反馈（按 report_id 定位，未传字段保持不变）"""

    report_id: str = Field(..., description="报告唯一标识")
    category: FeedbackCategory | None = Field(default=None, description="分类")
    title: str | None = Field(
        default=None, min_length=1, max_length=256, description="简短标题"
    )
    description: str | None = Field(
        default=None, min_length=1, description="详细描述"
    )
    mid: str | None = Field(
        default=None, description="提交者 mid（传 null 表示游客，数字字符串）"
    )
    uname: str | None = Field(default=None, max_length=128, description="提交者昵称")
    contact: str | None = Field(default=None, max_length=256, description="联系方式")
    status: FeedbackStatus | None = Field(default=None, description="处理状态")
    admin_remark: str | None = Field(default=None, description="处理备注")
    context: FeedbackContext | None = Field(
        default=None, description="报错上下文（整体覆盖）"
    )

    @field_validator("mid")
    @classmethod
    def _valid_mid(cls, value: str | None) -> str | None:
        return _validate_mid_str(value)


class FeedbackAdminGetRequest(SQLModel):
    """管理端查看单条反馈详情"""

    report_id: str = Field(..., description="报告唯一标识")


class FeedbackAdminDeleteRequest(SQLModel):
    """管理端删除反馈（支持单条 / 批量）"""

    report_ids: list[str] = Field(
        ..., min_length=1, description="要删除的报告唯一标识列表"
    )


class FeedbackAdminDeleteResp(SQLModel):
    """管理端批量删除反馈的响应"""

    deleted: int = Field(default=0, description="实际删除条数")
    report_ids: list[str] = Field(
        default_factory=list, description="请求删除的报告唯一标识列表"
    )


__all__ = [
    "FeedbackAdminCreateRequest",
    "FeedbackAdminDeleteRequest",
    "FeedbackAdminDeleteResp",
    "FeedbackAdminGetRequest",
    "FeedbackAdminItem",
    "FeedbackAdminListRequest",
    "FeedbackAdminListResp",
    "FeedbackAdminUpdateRequest",
    "FeedbackCategory",
    "FeedbackContext",
    "FeedbackItem",
    "FeedbackListRequest",
    "FeedbackListResp",
    "FeedbackStatus",
    "FeedbackSubmitRequest",
    "FeedbackSubmitResp",
]
