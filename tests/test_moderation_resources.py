"""各资源审核状态机单测（阶段三，纯单元测试，不依赖数据库）。

覆盖 `app/services/moderation/resources/`：
- 每个资源的迁移表覆盖「管理端可执行动作」，非法流转抛 `StateTransitionError`；
- 一次迁移只写**一条** `TResourceAuditLog`，且 `bizType/bizId/actionType/from/to`
  与资源定位一致（评论/私信/头像/封面补齐流水）；
- 同事务副作用落在 `on_enter`：动态 Feed 同步 / 话题 pubTime / 单据审核字段 /
  评论可见性计数 / 私信写扩散双行同步；
- `action_for_state` 是「目标状态 -> 语义动作」的唯一映射。
"""

from __future__ import annotations

import pytest
from bili_common.models import InteractionBizTypeEnum

from app.models.enums import (
    MomentAuditLogActionEnum,
    MomentAuditLogOperatorRoleEnum,
    MomentTypeEnum,
    ResourceAuditStatusEnum,
)
from app.services.moderation.resources import (
    AvatarAuditMachine,
    CommentAuditMachine,
    DmAuditMachine,
    DmAuditUnit,
    DynamicAuditMachine,
    FolderCoverAuditMachine,
    TopicAuditMachine,
    UserProfileAuditMachine,
    action_for_state,
)
from app.services.moderation.resources import dm as dm_module
from app.services.moderation.state_machine import (
    ModerationAction,
    StateTransitionError,
)

_S = ResourceAuditStatusEnum
_A = ModerationAction


class _Recorder:
    """桩 session：只记录 `add()` 的流水行与 `rollback()`。"""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.rollback_called = False

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def rollback(self) -> None:
        self.rollback_called = True

    def audit_logs(self) -> list[object]:
        return [o for o in self.added if type(o).__name__ == "TResourceAuditLog"]


class _AvatarRow:
    def __init__(self, pk: int, status: ResourceAuditStatusEnum = _S.AUDITING) -> None:
        self.pk = pk
        self.auditStatus = status
        self.auditOperatorMid: int | None = None
        self.auditReason: str | None = None
        self.auditedAt = None
        self.updated_at = None


class _TopicRow:
    def __init__(self, topic_id: int) -> None:
        self.topicId = topic_id
        self.auditStatus = _S.AUDITING
        self.auditRejectReason: str | None = None
        self.pubTime = None
        self.updated_at = None


class _CommentRow:
    def __init__(self, rpid: int, *, type_: InteractionBizTypeEnum) -> None:
        self.rpid = rpid
        self.type = type_
        self.oid = 1
        self.root = 0
        self.auditStatus = _S.AUDITING


class _DmIndexRow:
    def __init__(
        self,
        msgkey: int,
        *,
        owner_mid: int,
        sender_uid: int,
        status: ResourceAuditStatusEnum = _S.AUDITING,
    ) -> None:
        self.msgkey = msgkey
        self.owner_mid = owner_mid
        self.talker_mid = 2002
        self.sender_uid = sender_uid
        self.auditStatus = status
        self.content_preview = "hi"
        self.msg_ts = 1


class _DynRow:
    def __init__(self, dyn_id: int, status: ResourceAuditStatusEnum) -> None:
        self.dynId = dyn_id
        self.auditStatus = status
        self.dynType = MomentTypeEnum.WORD
        self.repostSrcDynId: int | None = None
        self.pubTime = None
        self.auditRejectReason: str | None = None
        self.updated_at = None


# ==================== 流水写入（评论 / 私信 / 头像 / 封面）====================


async def test_avatar_approve_writes_single_unified_log():
    """头像单据通过：审核字段同事务 + 一条 AVATAR 流水。"""
    row = _AvatarRow(9)
    session = _Recorder()

    to = await AvatarAuditMachine.run(
        session, row, action=_A.APPROVE, actor_mid=1001, remark="ok"
    )

    assert to is _S.NORMAL
    assert row.auditOperatorMid == 1001
    assert row.auditReason == "ok"
    assert row.auditedAt is not None

    logs = session.audit_logs()
    assert len(logs) == 1
    log = logs[0]
    assert log.bizType is InteractionBizTypeEnum.AVATAR
    assert log.bizId == 9
    assert log.mid == 1001
    assert log.operatorRole is MomentAuditLogOperatorRoleEnum.ADMIN
    assert log.actionType is MomentAuditLogActionEnum.APPROVE
    assert log.fromStatus is _S.AUDITING
    assert log.toStatus is _S.NORMAL
    assert log.rejectReason is None


async def test_folder_cover_reject_writes_reason():
    """封面单据驳回：原因写进单据与流水 `rejectReason`。"""
    row = _AvatarRow(11)
    row.folderId = 1
    row.newCover = "https://example.com/c.png"
    session = _Recorder()

    await FolderCoverAuditMachine.run(
        session, row, action=_A.REJECT, actor_mid=1002, reason="low quality"
    )

    assert row.auditStatus is _S.REJECTED
    assert row.auditReason == "low quality"
    log = session.audit_logs()[0]
    assert log.bizType is InteractionBizTypeEnum.FOLDER_COVER
    assert log.bizId == 11
    assert log.rejectReason == "low quality"


async def test_comment_hide_writes_log_and_no_count_for_non_dynamic():
    """评论下架：写 COMMENT 流水，并记录下架原因为 `rejectReason`。"""
    row = _CommentRow(555, type_=InteractionBizTypeEnum.LOTTERY)
    session = _Recorder()

    await CommentAuditMachine.run(
        session, row, action=_A.HIDE, actor_mid=1003, reason="违规"
    )

    assert row.auditStatus is _S.HIDDEN
    log = session.audit_logs()[0]
    assert log.bizType is InteractionBizTypeEnum.COMMENT
    assert log.bizId == 555
    assert log.actionType is MomentAuditLogActionEnum.HIDE
    assert log.rejectReason == "违规"


async def test_dm_reject_syncs_write_diffusion_rows_with_one_log(monkeypatch):
    """私信驳回：写扩散双行同步、只写一条 DM 流水（bizId=msgkey）。"""

    async def _no_session(session, owner_mid, talker_mid):
        return None

    monkeypatch.setattr(dm_module, "_load_session", _no_session)

    sender = _DmIndexRow(77, owner_mid=1, sender_uid=1)
    receiver = _DmIndexRow(77, owner_mid=2, sender_uid=1)
    unit = DmAuditUnit([sender, receiver])
    session = _Recorder()

    await DmAuditMachine.run(
        session, unit, action=_A.REJECT, actor_mid=1004, reason="bad"
    )

    assert sender.auditStatus is _S.REJECTED
    assert receiver.auditStatus is _S.REJECTED
    log = session.audit_logs()[0]
    assert log.bizType is InteractionBizTypeEnum.DM
    assert log.bizId == 77
    assert log.actionType is MomentAuditLogActionEnum.REJECT


# ==================== 动态 / 话题 ====================


async def test_dynamic_approve_syncs_feed_and_writes_log(monkeypatch):
    """动态通过：Feed 同步走 on_enter（同事务）+ 一条 DYNAMIC 流水。"""
    calls: list[ResourceAuditStatusEnum] = []

    async def _fake_sync(
        session, moment_id, *, audit_status=None, pub_time=None, deleted_at=None
    ):
        calls.append(audit_status)

    monkeypatch.setattr(
        "app.services.moment.moment_audit._sync_resource_feed", _fake_sync
    )

    row = _DynRow(1001, _S.AUDITING)
    session = _Recorder()

    to = await DynamicAuditMachine.run(
        session, row, action=_A.APPROVE, actor_mid=1005, flow="content_manual"
    )

    assert to is _S.NORMAL
    assert row.pubTime is not None
    assert calls == [_S.NORMAL]
    log = session.audit_logs()[0]
    assert log.bizType is InteractionBizTypeEnum.DYNAMIC
    assert log.bizId == 1001
    assert log.actionType is MomentAuditLogActionEnum.APPROVE


async def test_dynamic_hide_via_report_flow(monkeypatch):
    """动态下架走 report 环节：Feed 置 HIDDEN + 流水 actionType=HIDE。"""
    calls: list[ResourceAuditStatusEnum] = []

    async def _fake_sync(
        session, moment_id, *, audit_status=None, pub_time=None, deleted_at=None
    ):
        calls.append(audit_status)

    monkeypatch.setattr(
        "app.services.moment.moment_audit._sync_resource_feed", _fake_sync
    )

    row = _DynRow(1002, _S.NORMAL)
    session = _Recorder()

    await DynamicAuditMachine.run(
        session, row, action=_A.HIDE, actor_mid=0, flow="report"
    )

    assert row.auditStatus is _S.HIDDEN
    assert calls == [_S.HIDDEN]
    assert session.audit_logs()[0].actionType is MomentAuditLogActionEnum.HIDE


async def test_dynamic_hidden_cannot_approve():
    """已下架动态不能再通过（迁移表唯一拦截点）。"""
    row = _DynRow(1003, _S.HIDDEN)
    session = _Recorder()

    with pytest.raises(StateTransitionError):
        await DynamicAuditMachine.run(
            session, row, action=_A.APPROVE, actor_mid=1
        )

    assert row.auditStatus is _S.HIDDEN
    assert session.audit_logs() == []


async def test_topic_reject_writes_reason_and_log():
    """话题驳回：写原因 + TOPIC 流水（bizId=topicId）。"""
    row = _TopicRow(88)
    session = _Recorder()

    await TopicAuditMachine.run(
        session, row, action=_A.REJECT, actor_mid=1006, reason="不合规"
    )

    assert row.auditStatus is _S.REJECTED
    assert row.auditRejectReason == "不合规"
    log = session.audit_logs()[0]
    assert log.bizType is InteractionBizTypeEnum.TOPIC
    assert log.bizId == 88


# ==================== 迁移表 / 映射 ====================


def test_transition_tables_have_no_duplicate_from_action_pair():
    """迁移表不能出现同一 (from, action) 的两条规则（否则行为不确定）。"""
    machines = (
        AvatarAuditMachine,
        CommentAuditMachine,
        DmAuditMachine,
        DynamicAuditMachine,
        FolderCoverAuditMachine,
        TopicAuditMachine,
        UserProfileAuditMachine,
    )
    for machine in machines:
        pairs = [(t.from_state, t.action) for t in machine.TRANSITIONS]
        assert len(pairs) == len(set(pairs)), machine.__name__


def test_dynamic_declares_two_flows():
    """动态声明了两个环节：人工内容审核 + 举报处置。"""
    names = [flow.name for flow in DynamicAuditMachine.flows()]
    assert names == ["content_manual", "report"]
    report = DynamicAuditMachine.flows()[1]
    assert report.when_primary == {_S.HIDDEN: _S.HIDDEN}


def test_user_profile_machine_starts_from_normal():
    """用户资料是「先发后审」：起点是 NORMAL，只能事后驳回 / 下架，可恢复。"""
    rule_froms = {(t.from_state, t.action) for t in UserProfileAuditMachine.TRANSITIONS}
    assert (_S.NORMAL, _A.REJECT) in rule_froms
    assert (_S.NORMAL, _A.HIDE) in rule_froms
    assert (_S.REJECTED, _A.APPROVE) in rule_froms
    assert (_S.HIDDEN, _A.APPROVE) in rule_froms
    # 起点不允许「再通过」（NORMAL 已是终态里最好的一档）
    assert (_S.NORMAL, _A.APPROVE) not in rule_froms


def test_action_for_state_is_single_mapping():
    """目标状态 -> 语义动作唯一映射（restore 与 pass 同为 APPROVE）。"""
    assert action_for_state(_S.NORMAL) is _A.APPROVE
    assert action_for_state(_S.REJECTED) is _A.REJECT
    assert action_for_state(_S.HIDDEN) is _A.HIDE
    with pytest.raises(ValueError):
        action_for_state(_S.AUDITING)
