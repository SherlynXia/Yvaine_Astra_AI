# backend/proactive/__init__.py
"""主动对话模块：连接注册表 + 当场插话 +（后续）任务型/社交型主动"""

from proactive.connections import registry, ConnectionRegistry, ConnectionInfo

__all__ = ["registry", "ConnectionRegistry", "ConnectionInfo"]