"""消息系统「推送」模块的 FastAPI HTTP 接口（挂载在 /api/v1/message 下）。

通过 FastStream 的 FastAPI 插件（lifespan 接入）暴露标准 REST 接口，
供 FastapiApp / RPA-Browser / 前端（经 nodejs-pptr 转发）调用，
替代「直接调用 PushMe / PushPlus 第三方接口」的方式。

接口命名、返回结构均参考项目内其它微服务（RPA-Browser）：
- 路由前缀 /api/v1/message/push
- 统一返回 StandardResponse{code, data, msg}

认证说明（微服务间完全互信）：
不做令牌 / JWT 校验。用户信息由 app.dependencies.user 中的 FastAPI 依赖
从上游 nodejs-pptr 注入的 x-bili-* 请求头解析（网关侧已清除客户端伪造值并
重写为可信登录态）。推送时根据用户信息进行标注（标题前缀）。
"""

from fastapi import APIRouter

from app.core.broker import broker, message_exchange, message_queue
from app.core.database import SessionDep
from app.dependencies import CurrentUser
from app.models import (
    FeedbackRequest,
    PushMessage,
    PushMessagePayload,
    StandardResponse,
    TestPushRequest,
    TestPushResponse,
)
from app.services.feedback import persist_generic_feedback
from app.services.message.external.push import PushMessageService
from app.services.message.external.push_helper import format_user_label, merge_config

# 「推送」模块挂在消息系统路由 /api/v1/message 之下
router = APIRouter(prefix="/api/v1/message/push", tags=["push"])


@router.post("/push", response_model=StandardResponse, summary="投递推送到队列")
async def push_message(req: PushMessage, user: CurrentUser) -> StandardResponse:
    """投递一条推送请求到 RabbitMQ，由 message-service 消费者异步分发。

    等价于各微服务原先「直接调用 PushMe / PushPlus 接口」的逻辑，
    现在统一改为调用本接口，由 message-service 集中推送。
    上游透传的 x-bili-* 用户信息由 CurrentUser 依赖解析，
    在投递前直接拼进推送标题（标题前缀），便于消费者区分推送来源。

    微服务间完全互信，不做令牌校验。
    """
    # 将上游透传的用户信息写入推送标题，便于区分推送来源
    label = format_user_label(user)
    title = f"[{label}] {req.title}" if label else req.title
    # 转换为消息队列专用载体后再投递，HTTP 请求体与 MQ 消息模型解耦；
    # 携带接收人 mid，由消费者投递侧统一按用户「外部推送总开关」拦截。
    payload = PushMessagePayload(
        title=title,
        content=req.content,
        push_type=req.push_type,
        config=req.config,
        mid=int(user.mid) if user.mid else None,
    )
    try:
        await broker.publish(
            message=payload.model_dump(),
            exchange=message_exchange,
            routing_key="message.push",
            queue=message_queue,
        )
    except Exception as e:
        return StandardResponse(code=500, msg=f"发布推送消息失败: {e}")
    return StandardResponse(data={"title": title})


@router.post("/test", response_model=StandardResponse, summary="立即发送测试推送")
async def test_push(req: TestPushRequest, user: CurrentUser) -> StandardResponse:
    """立即发送一条测试推送（**同步直发、不过队列**），用于验证渠道配置。

    与 `/push` 的关键区别：本接口**绕过 RabbitMQ**，直接调用底层发送通道并等待
    其返回结果，把真实渠道（``sent_channels``）或真实错误（``msg`` / ``message``）
    回传调用方，便于前端「确认这次请求到底通没通」；不做用户级总开关拦截，
    因为「测试」是用户显式发起的连通性验证。渠道配置取自消息内 ``config``，
    为空时回落全局环境变量配置。
    """
    # 复用 push_helper 的合并逻辑：消息内 config 优先，否则回落全局环境变量配置
    merged = merge_config(
        PushMessagePayload(
            title=req.title,
            content=req.content,
            push_type=req.push_type,
            config=req.config,
        )
    )
    service = PushMessageService(merged, push_type=req.push_type)
    # 将上游透传的用户信息写入推送标题，便于区分推送来源
    title = req.title
    label = format_user_label(user)
    if label:
        title = f"[{label}] {title}"
    try:
        sent = await service.send(title, req.content)
        if not sent:
            # send 返回 None 表示没有任何已启用的推送渠道（未配置或全局/用户配置为空）
            return StandardResponse(
                code=400,
                msg="未找到可用的推送渠道，请检查通知配置（MESSAGE_CONFIG 或传入的 config）",
                data=TestPushResponse(
                    success=False,
                    message="无可用推送渠道",
                ),
            )
        return StandardResponse(
            data=TestPushResponse(
                success=True,
                message=f"测试推送成功（渠道：{sent}），请检查对应渠道是否收到",
                sent_channels=[sent],
            )
        )
    except Exception as e:
        return StandardResponse(
            code=500,
            msg=f"测试推送失败: {e}",
            data=TestPushResponse(success=False, message=f"测试推送失败：{e}"),
        )


@router.post("/feedback", response_model=StandardResponse, summary="提交用户反馈")
async def submit_feedback(
    req: FeedbackRequest, user: CurrentUser, session: SessionDep
) -> StandardResponse:
    """前端「反馈bug」弹窗提交反馈：统一落库 + 推送到站长自己的推送设置。

    2.73.0 起所有反馈统一由 be-message 管理：先写入 ``TUserFeedback``
    （可在管理端反馈页查看 / 处理），再按全局 ``MESSAGE_CONFIG`` 推送站长。
    本接口保留原路径以兼容旧前端；新代码请使用
    ``POST /api/v1/message/feedback/submit``（支持游客与富上下文）。
    """
    if not req.content or not req.content.strip():
        return StandardResponse(code=400, msg="反馈内容不能为空")

    # 统一落库（管理端可查），推送仍沿用「用户反馈|来源 + 用户标签」标题格式
    await persist_generic_feedback(
        session,
        user,
        content=req.content,
        contact=req.contact,
        source=req.source,
    )

    label = format_user_label(user)
    source = req.source.strip() if req.source else ""
    prefix = f"用户反馈|{source}" if source else "用户反馈"
    title = f"[{prefix}] {label}" if label else f"[{prefix}] 匿名用户"

    content = req.content.strip()
    if req.contact and req.contact.strip():
        content += f"\n\n联系方式: {req.contact.strip()}"

    # 反馈只发到站长自己的推送设置：config=None 回落全局 message_config
    merged = merge_config(
        PushMessagePayload(
            title=title,
            content=content,
            push_type="text",
            config=None,
        )
    )
    service = PushMessageService(merged, push_type="text")
    try:
        sent = await service.send(title, content)
        if not sent:
            # 已落库成功，推送只是增强：没有配置渠道也视为提交成功
            return StandardResponse(
                data=TestPushResponse(
                    success=True, message="反馈已保存（站长未配置推送渠道）"
                ),
            )
        return StandardResponse(
            data=TestPushResponse(success=True, message="反馈已提交给站长"),
        )
    except Exception as e:
        # 落库已成功，推送失败不回滚、不报错，避免用户重复提交
        return StandardResponse(
            data=TestPushResponse(
                success=True, message=f"反馈已保存（推送失败：{e}）"
            ),
        )
