import json
from pathlib import Path
from typing import Any

import httpx

from app.config import PROJECT_ROOT, settings

SANDBOX_ARTIFACT_DIR = PROJECT_ROOT / "data" / "artifacts" / "sandbox"


class AegisMCPClient:
    """标准 MCP Streamable HTTP (JSON-RPC 2.0) 客户端，用于调用隔壁 aegis-sandbox 安全执行沙箱。"""

    def __init__(
        self,
        mcp_url: str | None = None,
        timeout_sec: float | None = None,
    ) -> None:
        self.mcp_url = (mcp_url or settings.aegis_mcp_url).strip()
        self.base_url = (
            self.mcp_url[:-4].rstrip("/")
            if self.mcp_url.endswith("/mcp")
            else self.mcp_url.rstrip("/")
        )
        self.timeout_sec = float(timeout_sec or settings.aegis_timeout_sec)
        self._rpc_id = 0

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    async def _rpc(self, client: httpx.AsyncClient, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        resp = await client.post(self.mcp_url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        if data.get("error"):
            err = data["error"]
            raise RuntimeError(f"MCP RPC error ({err.get('code')}): {err.get('message')}")
        return data.get("result") or {}

    async def initialize(self, client: httpx.AsyncClient) -> dict[str, Any]:
        return await self._rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "clientInfo": {"name": "opspilot-agent", "version": "2.0.0"},
            },
        )

    async def list_tools(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        res = await self._rpc(client, "tools/list", {})
        return list(res.get("tools") or [])

    async def call_tool(
        self,
        client: httpx.AsyncClient,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        res = await self._rpc(client, "tools/call", {"name": name, "arguments": arguments})
        structured = res.get("structuredContent")
        if isinstance(structured, dict):
            parsed = dict(structured)
        else:
            content_list = res.get("content") or []
            text_val = content_list[0].get("text", "{}") if content_list else "{}"
            try:
                parsed = json.loads(text_val)
            except json.JSONDecodeError:
                parsed = {"raw_text": text_val}
        if res.get("isError"):
            parsed.setdefault("ok", False)
        return parsed

    async def download_artifact(
        self,
        client: httpx.AsyncClient,
        path_or_url: str,
        filename_hint: str,
    ) -> dict[str, Any]:
        """根据 aegis-sandbox 返回的相对路由（如 /api/v1/artifacts/art-xxxx）下载产物到本地目录。"""
        if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
            url = path_or_url
        else:
            url = f"{self.base_url}/{path_or_url.lstrip('/')}"

        resp = await client.get(url)
        resp.raise_for_status()
        raw_bytes = resp.content

        SANDBOX_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename_hint).name or "artifact.bin"
        local_path = SANDBOX_ARTIFACT_DIR / safe_name
        local_path.write_bytes(raw_bytes)

        return {
            "filename": safe_name,
            "local_path": local_path.relative_to(PROJECT_ROOT).as_posix(),
            "source_url": url,
            "size_bytes": len(raw_bytes),
            "is_valid_png": raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"),
        }

    async def run_stateful_reconciliation(
        self,
        orders_csv: str,
        ledgers_csv: str,
        analysis_code_step1: str,
        chart_code_step2: str,
        session_id: str | None = None,
        timeout_sec: float = 20.0,
    ) -> dict[str, Any]:
        """
        完整双轮 Stateful MCP 联动流程：
        initialize -> sandbox_create_or_get_session -> Step 1 (挂载 CSV + Pandas 精确核账)
        -> Step 2 (复用内存 DataFrame 生成 Matplotlib 异常差异图) -> 下载 PNG 产物 -> sandbox_release_session
        """
        leased_session_id = session_id or ""
        try:
            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                init_info = await self.initialize(client)
                tools = await self.list_tools(client)

                sess_res = await self.call_tool(
                    client,
                    "sandbox_create_or_get_session",
                    {"session_id": leased_session_id, "ttl_sec": 120} if leased_session_id else {"ttl_sec": 120},
                )
                leased_session_id = str(sess_res.get("session_id") or leased_session_id)
                if not leased_session_id:
                    return {
                        "ok": False,
                        "error": f"aegis-sandbox 未返回有效 session_id: {sess_res}",
                    }

                try:
                    step1 = await self.call_tool(
                        client,
                        "sandbox_exec_python",
                        {
                            "session_id": leased_session_id,
                            "code": analysis_code_step1,
                            "files": {
                                "orders.csv": orders_csv,
                                "ledgers.csv": ledgers_csv,
                            },
                            "timeout_sec": timeout_sec,
                        },
                    )
                    if not step1.get("ok"):
                        return {
                            "ok": False,
                            "stage": "step1_pandas_reconcile",
                            "session_id": leased_session_id,
                            "step1": step1,
                            "error": step1.get("stderr") or step1.get("block_reason") or "沙箱第 1 轮对账代码执行失败",
                        }

                    step2 = await self.call_tool(
                        client,
                        "sandbox_exec_python",
                        {
                            "session_id": leased_session_id,
                            "code": chart_code_step2,
                            "timeout_sec": timeout_sec,
                        },
                    )

                    downloaded_artifacts: list[dict[str, Any]] = []
                    for art in (step2.get("artifacts") or []):
                        rel_url = str(art.get("path_or_url") or "")
                        art_name = str(art.get("name") or "reconcile_diff.png")
                        if rel_url:
                            dl = await self.download_artifact(
                                client,
                                path_or_url=rel_url,
                                filename_hint=f"{leased_session_id}_{art_name}",
                            )
                            dl["mime"] = art.get("mime", "application/octet-stream")
                            dl["sandbox_artifact_path"] = rel_url
                            dl["opspilot_preview_url"] = f"/api/sandbox/artifacts/{dl['filename']}"
                            downloaded_artifacts.append(dl)

                    return {
                        "ok": bool(step1.get("ok") and step2.get("ok")),
                        "mcp_server": init_info.get("serverInfo") or {},
                        "mcp_tools_discovered": [t.get("name") for t in tools],
                        "session_id": leased_session_id,
                        "session_lease": sess_res,
                        "step1": step1,
                        "step2": step2,
                        "downloaded_artifacts": downloaded_artifacts,
                    }
                finally:
                    if leased_session_id:
                        try:
                            await self.call_tool(
                                client,
                                "sandbox_release_session",
                                {"session_id": leased_session_id},
                            )
                        except Exception:
                            pass
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            return {
                "ok": False,
                "sandbox_unavailable": True,
                "mcp_url": self.mcp_url,
                "error": f"无法连接 aegis-sandbox MCP 服务（{self.mcp_url}），请确认 aegisd 已启动：{exc}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "mcp_url": self.mcp_url,
                "error": f"调用 aegis-sandbox MCP 失败：{exc}",
            }


aegis_mcp_client = AegisMCPClient()
