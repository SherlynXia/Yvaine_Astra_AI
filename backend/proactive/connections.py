# backend/proactive/connections.py
"""房间活跃连接注册表 — 进程级状态

存储 room_id → {WebSocket: ConnectionInfo}
供主动对话推送、任务型主动、社交型主动使用。
"""

import asyncio
from dataclasses import dataclass
from typing import Optional

from fastapi import WebSocket


@dataclass
class ConnectionInfo:
    ws: WebSocket
    session_id: str
    user_id: str
    user_name: str


class ConnectionRegistry:
    """房间连接注册表（进程内单例，asyncio 安全）"""

    def __init__(self):
        self._by_ws: dict[WebSocket, ConnectionInfo] = {}
        self._by_room: dict[str, set[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def register(
        self,
        room_id: str,
        ws: WebSocket,
        session_id: str,
        user_id: str,
        user_name: str,
    ) -> None:
        info = ConnectionInfo(ws=ws, session_id=session_id,
                              user_id=user_id, user_name=user_name)
        async with self._lock:
            self._by_ws[ws] = info
            self._by_room.setdefault(room_id, set()).add(ws)

    async def unregister(self, ws: WebSocket) -> Optional[ConnectionInfo]:
        """断开时调用；没注册过返回 None（无害）"""
        async with self._lock:
            info = self._by_ws.pop(ws, None)
            if info is None:
                return None
            for room_ws in self._by_room.values():
                room_ws.discard(ws)
            return info

    def get(self, room_id: str) -> list[ConnectionInfo]:
        """当前房间所有活跃连接（快照，可安全遍历）"""
        ws_set = self._by_room.get(room_id)
        if not ws_set:
            return []
        return [self._by_ws[ws] for ws in list(ws_set) if ws in self._by_ws]

    def room_has_connection(self, room_id: str) -> bool:
        return bool(self._by_room.get(room_id))

    def snapshot(self) -> dict:
        """调试用：{room_id: [{user_id, user_name, session_id[:8]}...]}"""
        out = {}
        for room_id, ws_set in self._by_room.items():
            members = []
            for ws in ws_set:
                info = self._by_ws.get(ws)
                if info:
                    members.append({
                        "user_id": info.user_id,
                        "user_name": info.user_name,
                        "session_id": info.session_id[:8],
                    })
            out[room_id] = members
        return out


# 进程级单例
registry = ConnectionRegistry()