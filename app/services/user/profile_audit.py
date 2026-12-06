"""用户资料（昵称 / 个性签名）审核服务（2.72.0）。

**先发后审**模型：资料字段的违规拦截在写入前就由同步文本审核完成
（`/user_info/update` 里 `audit_text()` 命中即 422），因此这里不再排队等审，
而是把每次实际变更落成一张 **`NORMAL`（已通过）起点的审核单据**：

1. 用户改昵称 / 签名 → `record_change()` upsert 单据（`value` + `fallbackValue`）；
2. 管理端事后处置 → `rejected`（驳回）/ `hidden`（下架）：状态迁移走
   `UserProfileAuditMachine`（统一流水），`commit()` 之后把 pptr 公开字段
   **回滚到 `fallbackValue`**；
3. 恢复 → `normal`：把 `value` 写回 pptr；
4. 被处置后又改了新内容 → 单据回到 `normal`（写 APPROVE 流水），新值即时生效。

跨库（pptr Postgres）写与站内通知均为**弱依赖**：失败只告警，不回滚本表状态
（与头像审核一致）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bili_common.core.time_utils import to_unix_timestamp
from loguru import logger
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import new_pptr_session
from app.models.db import TResourceAuditLog, TUserProfileAudit
from app.models.enums import (
    AuditNoticeOutcomeEnum,
    MomentAuditLogActionEnum,
    MomentAuditLogOperatorRoleEnum,
    ResourceAuditStatusEnum,
    UserProfileFieldEnum,
)
from app.models.pptr_db import PptrUserDetail
from app.models.schemas.audit import AuditStatisticsResp
from app.models.schemas.user_profile_audit import (
    UserProfileAuditItem,
    UserProfileAuditListResp,
)
from app.services.audit.notify import send_audit_result_notice
from app.services.moderation.audit_statistics import agg_rows_to_resp, status_key
from app.services.moderation.resources import UserProfileAuditMachine
from app.services.moderation.state_machine import ModerationAction
from app.services.user.account import PptrUser

__all__ = ["FIELD_LABEL", "UserProfileAuditService"]

#: 字段 -> 对外中文名（通知 / 列表展示统一用）
FIELD_LABEL: dict[UserProfileFieldEnum, str] = {
    UserProfileFieldEnum.UNAME: "昵称",
    UserProfileFieldEnum.SIGN: "个性签名",
}

#: 站内跳转：资料处置后引导用户去「基本设置」页
_JUMP_URL = "/user/basic-info"


class UserProfileAuditService:
    """用户资料审核（先发后审）。"""

    # ==================== 用户侧：变更落单 ====================

    @staticmethod
    async def record_change(
        session: AsyncSession,
        *,
        mid: int,
        uname: str | None = None,
        sign: str | None = None,
        prev_uname: str | None = None,
        prev_sign: str | None = None,
    ) -> None:
        """把本次实际变更的字段 upsert 成 `NORMAL` 单据（不 commit，由调用方提交）。

        Args:
            session: MySQL 主库会话（与调用方同一事务）。
            mid: 资料所属用户。
            uname / sign: 本次提交的新值（None / 空串 = 本次不改该字段）。
            prev_uname / prev_sign: 变更前的公开值（处置时回滚到它）。
        """
        pairs: list[tuple[UserProfileFieldEnum, str, str | None]] = []
        if uname and uname != (prev_uname or ""):
            pairs.append((UserProfileFieldEnum.UNAME, uname, prev_uname))
        if sign and sign != (prev_sign or ""):
            pairs.append((UserProfileFieldEnum.SIGN, sign, prev_sign))

        for field, value, prev in pairs:
            await UserProfileAuditService._upsert(
                session, mid=mid, field=field, value=value, fallback=prev
            )

    @staticmethod
    async def _upsert(
        session: AsyncSession,
        *,
        mid: int,
        field: UserProfileFieldEnum,
        value: str,
        fallback: str | None,
    ) -> TUserProfileAudit:
        """写入 / 更新一张单据：新单据即 `NORMAL`；被处置过的单据经 APPROVE 回到 `NORMAL`。"""
        row = (
            await session.exec(
                select(TUserProfileAudit).where(
                    col(TUserProfileAudit.mid) == mid,
                    col(TUserProfileAudit.field) == field,
                )
            )
        ).one_or_none()

        now = datetime.now()
        if row is None:
            row = TUserProfileAudit(
                mid=mid,
                field=field,
                value=value,
                fallbackValue=fallback,
                auditStatus=ResourceAuditStatusEnum.NORMAL,
            )
            session.add(row)
            await session.flush()  # 取 pk（bizId）
            # 首次落单：CREATE 流水（审核起点 = 已通过）
            session.add(
                TResourceAuditLog(
                    bizType=UserProfileAuditMachine.biz_type,
                    bizId=int(row.pk),
                    mid=mid,
                    operatorRole=MomentAuditLogOperatorRoleEnum.AUTHOR,
                    fromStatus=None,
                    toStatus=ResourceAuditStatusEnum.NORMAL,
                    actionType=MomentAuditLogActionEnum.CREATE,
                    remark=f"{field.value}: {prev_text(fallback)} -> {value}",
                )
            )
            return row

        if row.auditStatus is not ResourceAuditStatusEnum.NORMAL:
            # 被处置过又提交了新内容：经状态机恢复（记一条 APPROVE 流水）
            await UserProfileAuditMachine.run(
                session,
                row,
                action=ModerationAction.APPROVE,
                actor_mid=mid,
                remark="用户重新提交资料",
            )
        row.value = value
        row.fallbackValue = fallback
        row.updated_at = now
        session.add(row)
        return row

    # ==================== 管理端：处置 / 恢复 ====================

    @staticmethod
    async def approve(
        session: AsyncSession,
        pk: int,
        *,
        operator_mid: int,
        remark: str | None = None,
    ) -> UserProfileAuditItem:
        """恢复资料展示：`REJECTED/HIDDEN → NORMAL`，并把 `value` 写回 pptr。"""
        return await UserProfileAuditService._apply(
            session,
            pk,
            action=ModerationAction.APPROVE,
            operator_mid=operator_mid,
            reason=None,
            remark=remark,
        )

    @staticmethod
    async def reject(
        session: AsyncSession,
        pk: int,
        *,
        operator_mid: int,
        reason: str,
        remark: str | None = None,
    ) -> UserProfileAuditItem:
        """驳回资料：`NORMAL → REJECTED`，并把 pptr 公开字段回滚到 `fallbackValue`。"""
        return await UserProfileAuditService._apply(
            session,
            pk,
            action=ModerationAction.REJECT,
            operator_mid=operator_mid,
            reason=reason,
            remark=remark,
        )

    @staticmethod
    async def hide(
        session: AsyncSession,
        pk: int,
        *,
        operator_mid: int,
        reason: str | None = None,
        remark: str | None = None,
    ) -> UserProfileAuditItem:
        """下架资料：`NORMAL → HIDDEN`，同样回滚 pptr 公开字段。"""
        return await UserProfileAuditService._apply(
            session,
            pk,
            action=ModerationAction.HIDE,
            operator_mid=operator_mid,
            reason=reason,
            remark=remark,
        )

    @staticmethod
    async def _apply(
        session: AsyncSession,
        pk: int,
        *,
        action: ModerationAction,
        operator_mid: int,
        reason: str | None,
        remark: str | None,
    ) -> UserProfileAuditItem:
        row = await session.get(TUserProfileAudit, pk)
        if row is None:
            raise ValueError("资料审核记录不存在")
        from_state = row.auditStatus

        await UserProfileAuditMachine.run(
            session,
            row,
            action=action,
            actor_mid=operator_mid,
            reason=reason,
            remark=remark,
        )
        await session.commit()
        await session.refresh(row)

        # 跨库写 pptr 公开字段（弱依赖）：处置回滚旧值，恢复写回新值
        target = (
            row.value
            if row.auditStatus is ResourceAuditStatusEnum.NORMAL
            else row.fallbackValue
        )
        written = await UserProfileAuditService._write_public_field(
            row.mid, row.field, target
        )
        if not written:
            logger.error(
                f"资料审核后写回 pptr 失败 mid={row.mid} field={row.field.value} "
                f"target={target!r}（线上公开值可能与审核状态不一致，需人工核对）"
            )

        if from_state is not row.auditStatus:
            await UserProfileAuditService._notify(row, from_state)

        briefs = await PptrUser.get_many([row.mid])
        return _to_item(row, briefs.of_mid(row.mid))

    # ==================== 管理端：列表 / 统计 ====================

    @staticmethod
    async def list_queue(
        session: AsyncSession,
        *,
        audit_status: ResourceAuditStatusEnum | None,
        page_num: int = 1,
        page_size: int = 20,
    ) -> UserProfileAuditListResp:
        """审核列表（默认全部状态，按更新时间倒序）。"""
        cond = (
            [col(TUserProfileAudit.auditStatus) == audit_status]
            if audit_status is not None
            else []
        )
        total = int(
            (
                await session.exec(
                    select(func.count()).select_from(TUserProfileAudit).where(*cond)
                )
            ).one()
            or 0
        )
        rows = (
            await session.exec(
                select(TUserProfileAudit)
                .where(*cond)
                .order_by(col(TUserProfileAudit.updated_at).desc())
                .offset((page_num - 1) * page_size)
                .limit(page_size)
            )
        ).all()

        mids = [r.mid for r in rows]
        briefs = await PptrUser.get_many(mids) if mids else None
        items = [
            _to_item(r, briefs.of_mid(r.mid) if briefs is not None else None)
            for r in rows
        ]
        return UserProfileAuditListResp(
            items=items,
            total=total,
            page_num=page_num,
            page_size=page_size,
        )

    @staticmethod
    async def statistics(session: AsyncSession) -> AuditStatisticsResp:
        """资料审核统计：按 auditStatus 聚合（与其它域同一口径）。"""
        rows = (
            await session.exec(
                select(TUserProfileAudit.auditStatus, func.count())
                .select_from(TUserProfileAudit)
                .group_by(TUserProfileAudit.auditStatus)
            )
        ).all()
        return agg_rows_to_resp([(None, status_key(s), c) for s, c in rows])

    # ==================== 内部：pptr 写 / 通知 ====================

    @staticmethod
    async def _write_public_field(
        mid: int, field: UserProfileFieldEnum, value: str | None
    ) -> bool:
        """把字段写回 pptr `TUserDetail`（独立会话；失败返回 False 只告警）。

        昵称有唯一约束：回滚目标可能已被他人占用，此时写入失败，
        由调用方告警并留待人工处理。
        """
        try:
            async with new_pptr_session() as ps:
                d = (
                    await ps.exec(
                        select(PptrUserDetail).where(
                            col(PptrUserDetail.mid) == mid
                        )
                    )
                ).first()
                if d is None:
                    return False
                setattr(d, field.value, (value or None))
                ps.add(d)
                await ps.commit()
            return True
        except Exception as e:
            logger.error(f"写回 pptr 资料字段失败 mid={mid} field={field.value}: {e}")
            return False

    @staticmethod
    async def _notify(row: TUserProfileAudit, from_state: ResourceAuditStatusEnum):
        """状态实际变化 → 站内通知用户（弱依赖）。"""
        outcome = (
            AuditNoticeOutcomeEnum.RESTORED
            if row.auditStatus is ResourceAuditStatusEnum.NORMAL
            else (
                AuditNoticeOutcomeEnum.REJECTED
                if row.auditStatus is ResourceAuditStatusEnum.REJECTED
                else AuditNoticeOutcomeEnum.HIDDEN
            )
        )
        try:
            await send_audit_result_notice(
                row.mid,
                subject_label=FIELD_LABEL[row.field],
                resource_id=int(row.pk),
                outcome=outcome,
                reason=row.auditReason,
                jump_url=_JUMP_URL,
                excerpt=row.value if outcome is not AuditNoticeOutcomeEnum.RESTORED else None,
                creator_mid=int(row.auditOperatorMid or 0),
            )
        except Exception as e:
            logger.warning(f"资料审核结果通知投递失败（弱依赖）: {e}")


def prev_text(value: str | None) -> str:
    """流水 remark 里展示"变更前值"：空值显式标出来，便于审计。"""
    return f"{value!r}" if value else "<empty>"


def _to_item(row: TUserProfileAudit, brief: Any) -> UserProfileAuditItem:
    return UserProfileAuditItem(
        pk=int(row.pk),
        midStr=str(row.mid),
        field=row.field.value,
        fieldLabel=FIELD_LABEL[row.field],
        value=row.value,
        fallbackValue=row.fallbackValue,
        authorName=getattr(brief, "name", None) if brief else None,
        authorAvatar=getattr(brief, "avatar", None) if brief else None,
        auditStatus=row.auditStatus.name,
        auditReason=row.auditReason,
        auditOperatorMidStr=(
            str(row.auditOperatorMid) if row.auditOperatorMid else None
        ),
        auditedAt=to_unix_timestamp(row.auditedAt),
        createdAt=to_unix_timestamp(row.created_at),
    )
