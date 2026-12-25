"""Expose only the SIC MCP tools that a DSPy role is allowed to call."""

import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import dspy
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


READ = {"sic_config", "sic_quote", "sic_list_tasks", "sic_read_task"}
LOCAL_SPEND_LIMIT_USDC = "25"
ROLE_WRITES = {
    "poster": {"sic_post_task", "sic_accept", "sic_dispute", "sic_refund"},
    "worker": {"sic_claim", "sic_submit"},
}
SERVER = Path(__file__).parent / "node_modules" / "sic-escrow-mcp" / "dist" / "mcp.js"
LOCAL_RPC = build_opener(ProxyHandler({}))


def rpc(url, method, *params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    request = Request(url, body.encode(), {"Content-Type": "application/json"})
    with LOCAL_RPC.open(request, timeout=3) as response:
        payload = json.load(response)
    if "error" in payload:
        raise RuntimeError(f"Local RPC failed: {method}")
    return payload["result"]


@asynccontextmanager
async def local_tools(url, escrow, usdc, role, *, enable_writes=False, key=None):
    endpoint = urlsplit(url)
    if endpoint.scheme != "http" or endpoint.netloc != f"127.0.0.1:{endpoint.port}":
        raise ValueError("A loopback Anvil RPC endpoint is required")
    if int(rpc(url, "eth_chainId"), 16) != 31337:
        raise ValueError("Only the local demo chain (31337) is allowed")
    if role not in ROLE_WRITES:
        raise ValueError("Unknown SIC role")
    if enable_writes and not key:
        raise ValueError("Local writes require a test signer")

    env = {
        "SIC_RPC_URL": url,
        "SIC_ESCROW_ADDRESS": escrow,
        "SIC_USDC_ADDRESS": usdc,
        "SIC_MAINNET": "false",
        "SIC_MCP_ALLOW_WRITES": "true" if enable_writes else "false",
        "SIC_MCP_MAX_TASK_USDC": LOCAL_SPEND_LIMIT_USDC,
    }
    if enable_writes:
        env["SIC_PRIVATE_KEY"] = key
    permitted = READ | ROLE_WRITES[role] if enable_writes else READ
    server = StdioServerParameters(command="node", args=[str(SERVER)], env=env)
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        available = (await session.list_tools()).tools
        yield {
            tool.name: dspy.Tool.from_mcp_tool(session, tool)
            for tool in available
            if tool.name in permitted
        }


async def call(tools, name, **arguments):
    return json.loads(await tools[name].acall(**arguments))
