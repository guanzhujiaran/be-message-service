"""统一审核状态机（骨架 + 各资源机器）。

本包承载"审核/处置状态机"的**模板方法 + 显式迁移表 + 副作用钩子**，把动态 /
话题 / 评论 / 私信 / 头像 / 封面等所有审核对象的流转收敛到同一套实现，并让所有
流转统一写 `TResourceAuditLog` 通用审核流水。

分层
----
- `state_machine.py`：`AuditStateMachine` 模板（读当前态 → 查迁移表 → 写状态列 →
  `on_enter` 同事务副作用 → 写流水），非法流转在 `transition()` 单一入口抛
  `StateTransitionError`；
- `flow.py`：`AuditFlow` / `AuditFlowOrchestrator` 多环节编排（主状态由编排器
  单一入口联动）；
- `resources/`：各资源机器（`DynamicAuditMachine` / `TopicAuditMachine` /
  `AvatarAuditMachine` / `FolderCoverAuditMachine` / `CommentAuditMachine` /
  `DmAuditMachine`），业务侧只经其 `run()` 迁移；
- `audit_statistics.py`：审核统计聚合工具。

阶段边界
--------
- 阶段一：只新增骨架（语义动作 / 迁移表 / 基类 / 映射器）+ 单测；
- 阶段二：统一 `ResourceAuditStatusEnum`、列名统一 `auditStatus`；
- 阶段三：存量调用迁移到 `resources/` 各机器，评论 / 私信 / 头像 / 封面补齐审核流水。

本包的 `resources/` 会 import 业务表模型；`state_machine.py` / `flow.py` 保持自包含
（不 import 具体资源），避免循环依赖。
"""
