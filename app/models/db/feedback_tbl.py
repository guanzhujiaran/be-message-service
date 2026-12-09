"""用户反馈表（be-message 统一管理全站反馈）。

全站所有反馈入口（首页 / 抽奖数据页「反馈bug」、RPA「反馈问题」、MCP 上报等）
统一落这一张表，再由 be-message 管理端接口做查看 / 补录 / 编辑 / 删除。

字段与用户端提交契约保持一致：

- ``report_id``：业务唯一标识（uuid hex），供回查与通知幂等；
- ``mid`` / ``uname``：登录态提交者；游客为 ``None``（可留 ``contact`` 便于回访）；
- ``category``：bug / suggestion / other；
- ``context``：JSON 文本（来源、关联动作 / 工作流 / 运行 / 浏览器、错误摘要与详情等）；
- ``status``：pending / resolved / ignored，管理端维护；
- ``handled_by`` / ``handled_at`` / ``admin_remark``：管理端处理留痕。
"""


from pydantic import NaiveDatetime
from sqlalchemy import BIGINT, Text
from sqlmodel import Column, Field

from app.models.db.base_tbl import TimestampMixin


class TUserFeedback(TimestampMixin, table=True):
    """用户反馈表（统一承接全站反馈）。"""

    __tablename__ = "TUserFeedback"
    __table_args__ = {"extend_existing": True}

    id: int | None = Field(default=None, primary_key=True)

    # 报告唯一标识（uuid hex），供回查与通知幂等
    report_id: str = Field(
        index=True, unique=True, max_length=64, description="报告唯一标识"
    )

    # 提交者 mid（未登录提交为 None）
    mid: int | None = Field(default=None, sa_type=BIGINT, index=True)

    # 提交者昵称快照（登录态由网关注入的 x-bili-uname，未登录为 None）
    uname: str | None = Field(default=None, max_length=128)

    # 联系方式（未登录用户填写邮箱 / QQ 等，便于回访）
    contact: str | None = Field(default=None, max_length=256)

    # 分类：bug / suggestion / other
    category: str = Field(default="bug", max_length=32)

    # 简短标题
    title: str = Field(max_length=256)

    # 详细描述（错误现象 / 期望）
    description: str = Field(sa_column=Column(Text))

    # 错误上下文 JSON（source/action_id/workflow_id/run_id/browser_id/error_*）
    context: str = Field(default="", sa_column=Column(Text))

    # 处理状态：pending / resolved / ignored
    status: str = Field(default="pending", max_length=32, index=True)

    # 管理端处理备注（处理结论 / 沟通记录）
    admin_remark: str = Field(default="", sa_column=Column(Text))

    # 处理人 mid（管理端最近一次处理反馈的管理员）
    handled_by: int | None = Field(default=None, sa_type=BIGINT)

    # 处理时间（首次置为非 pending 的时间；naive datetime，与 BaseTimestamp 口径一致）
    handled_at: NaiveDatetime | None = Field(default=None)


__all__ = ["TUserFeedback"]
