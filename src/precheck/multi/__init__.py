"""多 Agent 集群 —— B4 加分项。

子 Agent 不互相对话，只走黑板 + 结构化任务包：
- 可复现（同一输入永远产出同一批任务包）
- 成本可控（无"你问我答"的额外 token）
- 易观测（黑板是一张表）
"""
from .blackboard import Blackboard, SubAgentResult, TaskPackage
from .orchestrator import Orchestrator, OrchestratorResult

__all__ = ["Blackboard", "SubAgentResult", "TaskPackage", "Orchestrator", "OrchestratorResult"]
