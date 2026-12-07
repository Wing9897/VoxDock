"""Lightweight async stdio JSON-RPC 2.0 MCP Client (`backend/mcp/mcp_servers.json`)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import BACKEND_DIR

logger = logging.getLogger("english-tutor.mcp")

MCP_CONFIG_PATH = BACKEND_DIR / "mcp" / "mcp_servers.json"


@dataclass(frozen=True)
class MCPServerConfig:
    id: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    description: str = ""


def list_mcp_servers(config_path: Path | None = None) -> list[MCPServerConfig]:
    """Read configured external MCP servers from `backend/mcp/mcp_servers.json`."""
    target = config_path or MCP_CONFIG_PATH
    if not target.exists():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse %s: %s", target, exc)
        return []

    raw_servers = data.get("servers", {})
    if not isinstance(raw_servers, dict):
        return []

    result: list[MCPServerConfig] = []
    for sid, cfg in raw_servers.items():
        if not isinstance(cfg, dict) or not cfg.get("command"):
            continue
        result.append(
            MCPServerConfig(
                id=str(sid),
                command=str(cfg["command"]),
                args=[str(a) for a in cfg.get("args", [])],
                env={str(k): str(v) for k, v in cfg.get("env", {}).items()},
                description=str(cfg.get("description", "")),
            )
        )
    return result


class _StdioMCPConnection:
    """Single stdio JSON-RPC 2.0 session with an external MCP server."""

    def __init__(self, cfg: MCPServerConfig) -> None:
        self.cfg = cfg
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._lock = asyncio.Lock()
        self.tools: list[dict[str, Any]] = []

    async def connect(self) -> None:
        merged_env = {**os.environ, **self.cfg.env} if self.cfg.env else None
        self._proc = await asyncio.create_subprocess_exec(
            self.cfg.command,
            *self.cfg.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=merged_env,
        )
        await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "english-tutor-desktop", "version": "1.0.0"},
            },
        )
        await self._notify("notifications/initialized", {})
        resp = await self._request("tools/list", {})
        self.tools = resp.get("tools", []) if isinstance(resp, dict) else []
        logger.info("MCP server '%s' connected (%d tools)", self.cfg.id, len(self.tools))

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        resp = await self._request("tools/call", {"name": tool_name, "arguments": arguments})
        if not isinstance(resp, dict):
            return str(resp)
        parts: list[str] = []
        for item in resp.get("content", []):
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts).strip() or json.dumps(resp, ensure_ascii=False)

    async def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            return
        payload = json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n"
        self._proc.stdin.write(payload.encode("utf-8"))
        await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        if not self._proc or not self._proc.stdin or not self._proc.stdout:
            raise RuntimeError(f"MCP server '{self.cfg.id}' is not running")

        async with self._lock:
            req_id = self._next_id
            self._next_id += 1
            payload = (
                json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
                + "\n"
            )
            self._proc.stdin.write(payload.encode("utf-8"))
            await self._proc.stdin.drain()

            while True:
                line_bytes = await asyncio.wait_for(self._proc.stdout.readline(), timeout=15.0)
                if not line_bytes:
                    raise EOFError(f"MCP server '{self.cfg.id}' closed stdout")
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("id") == req_id:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"]))
                    return msg.get("result")


class MCPHub:
    """Manages active MCP server connections for a single voice session."""

    def __init__(self) -> None:
        self._conns: list[_StdioMCPConnection] = []
        self._tool_routes: dict[str, tuple[_StdioMCPConnection, str]] = {}

    async def start(self, enabled_server_ids: list[str]) -> None:
        if not enabled_server_ids:
            return
        wanted = set(enabled_server_ids)
        for cfg in list_mcp_servers():
            if cfg.id not in wanted:
                continue
            conn = _StdioMCPConnection(cfg)
            try:
                await conn.connect()
                self._conns.append(conn)
                for tool in conn.tools:
                    orig_name = str(tool.get("name", ""))
                    if not orig_name:
                        continue
                    exposed = f"mcp_{cfg.id}_{orig_name}"
                    self._tool_routes[exposed] = (conn, orig_name)
            except Exception as exc:
                logger.warning("Could not start MCP server '%s': %s", cfg.id, exc)
                await conn.close()

    def get_openai_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for conn in self._conns:
            for t in conn.tools:
                orig_name = str(t.get("name", ""))
                if not orig_name:
                    continue
                exposed = f"mcp_{conn.cfg.id}_{orig_name}"
                schema = t.get("inputSchema") or {"type": "object", "properties": {}}
                tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": exposed,
                            "description": str(t.get("description", "")),
                            "parameters": schema,
                        },
                    }
                )
        return tools

    def has_tool(self, name: str) -> bool:
        return name in self._tool_routes

    async def execute_tool(self, name: str, args: dict[str, Any]) -> str:
        route = self._tool_routes.get(name)
        if route is None:
            return f"Unknown MCP tool: {name}"
        conn, orig_name = route
        return await conn.call_tool(orig_name, args)

    async def close_all(self) -> None:
        for conn in self._conns:
            await conn.close()
        self._conns.clear()
        self._tool_routes.clear()
