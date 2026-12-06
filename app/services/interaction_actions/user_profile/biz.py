"""用户资料（USER_PROFILE）资源类（2.72.0）。

昵称 / 个性签名的审核**先发后审**：单据以 `NORMAL` 为起点，管理端只做事后处置
（驳回 / 下架）与恢复。本类只负责把通用审核接口
（`POST /api/v1/audit/approve|reject`）的动作落到
`UserProfileAuditService`（状态迁移走 `UserProfileAuditMachine`，统一写流水）。

资源定位：`bizType=USER_PROFILE`，`bizId=TUserProfileAudit.pk`。

不实现举报类方法（`report` / `resolve_accused`）：资料单据不是可举报资源——
被举报对象是**用户**（`USER` 资源，bizId = mid），两者不要混用。
"""

from bili_common.models import InteractionBizTypeEnum

from app.models.db import TUserProfileAudit
from app.services.interaction_actions.base import InteractionAclScopeEnum
from app.services.interaction_actions.base_biz import BaseBiz, biz_action
from app.services.user.profile_audit import UserProfileAuditService

__all__ = ["UserProfileBiz"]


class UserProfileBiz(BaseBiz):
    """用户资料审核单据资源。"""

    _biz_type = InteractionBizTypeEnum.USER_PROFILE
    error_messages = {
        "not_found": "资料审核记录不存在",
        "invalid": "参数不合法",
    }

    def _pk(self) -> int:
        try:
            return int(self.biz_id)
        except (TypeError, ValueError) as e:
            raise ValueError("资料审核记录 id 不合法") from e

    async def check_exists(self) -> bool:
        """单据存在性（按 pk 直查本表）。"""
        return await self.session.get(TUserProfileAudit, self._pk()) is not None

    # ==================== 审核（通用审核接口入口）====================

    @biz_action(acl=[InteractionAclScopeEnum.AUDITOR_ONLY], require_resource=False)
    async def audit_approve(self, remark: str | None = None, **kwargs):
        """审核通过 = 恢复展示：`REJECTED/HIDDEN → NORMAL`，新值写回 pptr。"""
        return await UserProfileAuditService.approve(
            self.session,
            self._pk(),
            operator_mid=int(self.actor_mid or 0),
            remark=remark,
        )

    @biz_action(acl=[InteractionAclScopeEnum.AUDITOR_ONLY], require_resource=False)
    async def audit_reject(
        self, reject_reason: str | None = None, remark: str | None = None, **kwargs
    ):
        """审核驳回：`NORMAL → REJECTED`，pptr 公开字段回滚到变更前值。"""
        return await UserProfileAuditService.reject(
            self.session,
            self._pk(),
            operator_mid=int(self.actor_mid or 0),
            reason=reject_reason or remark or "",
            remark=remark,
        )

    @biz_action(acl=[InteractionAclScopeEnum.AUDITOR_ONLY], require_resource=False)
    async def hide(
        self, *, operator_mid: int = 0, reason: str | None = None, **kwargs
    ) -> None:
        """下架（举报处置 / 管理端处置）：`NORMAL → HIDDEN`，同样回滚 pptr。"""
        await UserProfileAuditService.hide(
            self.session,
            self._pk(),
            operator_mid=int(operator_mid or self.actor_mid or 0),
            reason=reason,
            remark=kwargs.get("remark"),
        )
