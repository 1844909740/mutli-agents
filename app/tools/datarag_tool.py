"""DataRAG knowledge-base data analysis tools.

Wraps the DataRAG HTTP API (``/api/v1``) as Strands tools so the multi-agent
system can query ingested knowledge bases:

- list knowledge bases / structured tables
- hybrid analysis (``POST /analysis``): structured SQL, unstructured RAG QA,
  or a combination
- read-only SQL over structured tables (``POST /analysis/sql``)
- whitelisted Pandas operations (``POST /analysis/pandas``)

Configuration (read from environment / ``.env``):
    DATARAG_BASE_URL  default http://127.0.0.1:8010
    DATARAG_API_PREFIX default /api/v1
    DATARAG_EMAIL / DATARAG_PASSWORD  used to obtain a JWT via /auth/login
    DATARAG_TOKEN     optional pre-issued bearer token (skips login)
    DATARAG_TIMEOUT   request timeout in seconds (default 120)
"""
from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from dotenv import load_dotenv
from strands import tool

load_dotenv()

DATARAG_BASE_URL = os.getenv("DATARAG_BASE_URL", "http://127.0.0.1:8010").rstrip("/")
DATARAG_API_PREFIX = os.getenv("DATARAG_API_PREFIX", "/api/v1").rstrip("/")
DATARAG_TIMEOUT = float(os.getenv("DATARAG_TIMEOUT", "120"))

ANALYSIS_MODES = {"auto", "structured", "unstructured", "hybrid"}
PANDAS_OPERATIONS = {
    "describe",
    "aggregate",
    "filter",
    "sort",
    "value_counts",
    "correlation",
    "trend",
    "top_n",
}

_token_lock = threading.Lock()
_token_cache: str | None = os.getenv("DATARAG_TOKEN") or None


class DataRagError(RuntimeError):
    """Raised when the DataRAG service cannot be reached or returns an error."""


# ---------------------------------------------------------------------------
# HTTP / auth helpers
# ---------------------------------------------------------------------------
def _request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    token: str | None = None,
    timeout: float | None = None,
) -> Any:
    url = f"{DATARAG_BASE_URL}{DATARAG_API_PREFIX}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(request, timeout=timeout or DATARAG_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
            message = payload.get("message") or payload.get("detail") or raw
        except (json.JSONDecodeError, AttributeError):
            message = raw
        if isinstance(message, (dict, list)):
            message = json.dumps(message, ensure_ascii=False)
        raise DataRagError(
            f"DataRAG {method} {path} -> HTTP {exc.code}: {str(message)[:500]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise DataRagError(f"无法连接 DataRAG 服务 {DATARAG_BASE_URL}: {exc.reason}") from exc

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DataRagError(f"DataRAG 返回非 JSON 响应: {raw[:200]}") from exc

    # DataRAG wraps responses in {"code": 0, "message": ..., "data": ...}
    if isinstance(payload, dict) and "code" in payload:
        if payload.get("code") != 0:
            raise DataRagError(
                f"DataRAG 错误 ({payload.get('code')}): {payload.get('message') or payload}"
            )
        return payload.get("data")
    return payload


def _login() -> str:
    email = os.getenv("DATARAG_EMAIL", "").strip()
    password = os.getenv("DATARAG_PASSWORD", "")
    if not email or not password:
        raise DataRagError(
            "未配置 DataRAG 凭据：请设置 DATARAG_EMAIL / DATARAG_PASSWORD 或 DATARAG_TOKEN"
        )
    data = _request("POST", "/auth/login", {"email": email, "password": password})
    token = (data or {}).get("access_token")
    if not token:
        raise DataRagError(f"DataRAG 登录失败：未返回 access_token ({data})")
    return token


def _get_token(force_refresh: bool = False) -> str:
    global _token_cache
    with _token_lock:
        if _token_cache is None or force_refresh:
            _token_cache = _login()
        return _token_cache


def _api(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
) -> Any:
    """Call an authenticated DataRAG endpoint, refreshing the JWT once on 401."""
    token = _get_token()
    try:
        return _request(method, path, body, token=token, timeout=timeout)
    except DataRagError as exc:
        if "HTTP 401" not in str(exc):
            raise
        logging.info("DataRAG token expired/invalid, re-logging in")
        token = _get_token(force_refresh=True)
        return _request(method, path, body, token=token, timeout=timeout)


# ---------------------------------------------------------------------------
# Raw helpers (return Python data, used by FastAPI endpoints and tools)
# ---------------------------------------------------------------------------
def _kb_summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "description": item.get("description"),
        "doc_count": item.get("doc_count"),
        "chunk_count": item.get("chunk_count"),
        "chunk_method": item.get("chunk_method"),
        "embedding_model": item.get("embedding_model"),
        "rerank_model": item.get("rerank_model"),
    }


def datarag_list_knowledge_bases_raw() -> list[dict[str, Any]]:
    data = _api("GET", "/knowledge-bases?page=1&page_size=100")
    items = data.get("items", []) if isinstance(data, dict) else (data or [])
    return [_kb_summary(item) for item in items]


def datarag_list_tables_raw(knowledge_base_id: str) -> list[dict[str, Any]]:
    kb_id = urllib.parse.quote(knowledge_base_id, safe="")
    data = _api("GET", f"/knowledge-bases/{kb_id}/tables")
    tables = data if isinstance(data, list) else []
    return [
        {
            "id": t.get("id"),
            "kb_id": t.get("kb_id"),
            "name": t.get("name"),
            "physical_name": t.get("physical_name"),
            "source_type": t.get("source_type"),
            "columns": t.get("columns"),
            "row_count": t.get("row_count"),
        }
        for t in tables
    ]


def resolve_kb_ids(knowledge_base_ids: list[str] | None = None) -> list[str]:
    """Resolve KB ids or names; when empty, use every accessible knowledge base."""
    if not knowledge_base_ids:
        return [kb["id"] for kb in datarag_list_knowledge_bases_raw() if kb.get("id")]
    kbs = datarag_list_knowledge_bases_raw()
    by_id = {kb["id"]: kb["id"] for kb in kbs if kb.get("id")}
    by_name = {(kb.get("name") or "").strip().lower(): kb["id"] for kb in kbs if kb.get("id")}
    resolved: list[str] = []
    for raw in knowledge_base_ids:
        ref = str(raw).strip()
        if not ref:
            continue
        kb_id = by_id.get(ref) or by_name.get(ref.lower()) or ref
        if kb_id not in resolved:
            resolved.append(kb_id)
    return resolved


def _resolve_single_kb_id(knowledge_base_id: str) -> str:
    return resolve_kb_ids([knowledge_base_id])[0]


def datarag_analyze_raw(
    question: str,
    knowledge_base_ids: list[str] | None = None,
    mode: str = "auto",
    top_k: int = 6,
) -> dict[str, Any]:
    if mode not in ANALYSIS_MODES:
        raise DataRagError(f"不支持的 mode '{mode}'，可选: {', '.join(sorted(ANALYSIS_MODES))}")
    kb_ids = resolve_kb_ids(knowledge_base_ids)
    if not kb_ids:
        raise DataRagError("没有可用的知识库，请确认 DataRAG 中已创建数据集且当前账号可访问")
    body = {
        "question": question,
        "knowledge_base_ids": kb_ids,
        "mode": mode,
        "top_k": int(top_k),
        "stream": False,
    }
    result = _api("POST", "/analysis", body)
    if isinstance(result, dict):
        result["_knowledge_base_ids"] = kb_ids
    return result


def datarag_sql_raw(knowledge_base_id: str, sql: str, max_rows: int = 100) -> dict[str, Any]:
    body = {
        "knowledge_base_id": _resolve_single_kb_id(knowledge_base_id),
        "sql": sql,
        "max_rows": int(max_rows),
    }
    return _api("POST", "/analysis/sql", body)


def datarag_pandas_raw(
    knowledge_base_id: str,
    table: str,
    operation: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    op = (operation or "").strip().lower()
    if op not in PANDAS_OPERATIONS:
        raise DataRagError(
            f"不支持的 pandas 操作 '{operation}'，可选: {', '.join(sorted(PANDAS_OPERATIONS))}"
        )
    body = {
        "knowledge_base_id": _resolve_single_kb_id(knowledge_base_id),
        "table": table,
        "operation": op,
        "params": params or {},
    }
    return _api("POST", "/analysis/pandas", body)


# ---------------------------------------------------------------------------
# Formatting helpers for LLM tool output
# ---------------------------------------------------------------------------
def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _compact_analysis(result: dict[str, Any], max_rows: int = 20, max_citations: int = 10) -> dict[str, Any]:
    tables = []
    for table in result.get("tables") or []:
        rows = table.get("rows") or []
        tables.append(
            {
                "title": table.get("title"),
                "columns": table.get("columns") or [],
                "rows": rows[:max_rows],
                "row_count": len(rows),
                "truncated": bool(table.get("truncated")) or len(rows) > max_rows,
            }
        )

    citations = []
    for citation in (result.get("citations") or [])[:max_citations]:
        citations.append(
            {
                "index": citation.get("index"),
                "document_name": citation.get("document_name"),
                "title": citation.get("title"),
                "page": citation.get("page"),
                "sheet": citation.get("sheet"),
                "snippet": (citation.get("snippet") or "")[:400],
            }
        )

    plan = result.get("plan") or {}
    plan_brief: dict[str, Any] = {"mode": result.get("mode") or plan.get("mode")}
    for key in ("intent", "sql", "table", "row_count", "truncated"):
        if key in plan:
            plan_brief[key] = plan[key]
    for nested in ("structured", "unstructured"):
        if isinstance(plan.get(nested), dict):
            nested_brief = {
                k: plan[nested][k]
                for k in ("table", "sql", "row_count", "truncated", "retrieved", "knowledge_base_ids")
                if k in plan[nested]
            }
            if nested_brief:
                plan_brief[nested] = nested_brief

    return {
        "question": result.get("question"),
        "mode": result.get("mode"),
        "answer": result.get("answer"),
        "tables": tables,
        "citations": citations,
        "plan": plan_brief,
        "took_ms": result.get("took_ms"),
        "trace": [
            {
                "name": step.get("name"),
                "type": step.get("type"),
                "status": step.get("status"),
                "duration_ms": step.get("duration_ms"),
                "error": step.get("error"),
            }
            for step in (result.get("trace") or [])
        ],
        "knowledge_base_ids": result.get("_knowledge_base_ids"),
    }


# ---------------------------------------------------------------------------
# Strands tools
# ---------------------------------------------------------------------------
@tool
def datarag_list_knowledge_bases() -> str:
    """列出 DataRAG 中可访问的知识库（数据集）：返回 id、名称、描述、文档数、chunks 数与模型配置。"""
    try:
        return _dumps(datarag_list_knowledge_bases_raw())
    except Exception as exc:  # noqa: BLE001 - tools return errors as text
        logging.error("datarag_list_knowledge_bases failed: %s", exc)
        return f"获取 DataRAG 知识库列表失败: {exc}"


@tool
def datarag_list_tables(knowledge_base_id: str) -> str:
    """列出指定知识库中的结构化数据表及其列定义与行数。

    Args:
        knowledge_base_id: 知识库 ID（来自 datarag_list_knowledge_bases）
    """
    try:
        return _dumps(datarag_list_tables_raw(knowledge_base_id))
    except Exception as exc:  # noqa: BLE001
        logging.error("datarag_list_tables failed: %s", exc)
        return f"获取 DataRAG 结构化表列表失败: {exc}"


@tool
def datarag_analyze(
    question: str,
    knowledge_base_ids: str = "",
    mode: str = "auto",
    top_k: int = 6,
) -> str:
    """对 DataRAG 知识库执行智能数据分析，返回带来源引用的答案、结果表格与执行轨迹。

    Args:
        question: 要分析的问题，需明确、具体（例如“统计各设备的记录数量”）
        knowledge_base_ids: 逗号分隔的知识库 ID 或名称；留空时使用全部可访问知识库
        mode: auto | structured | unstructured | hybrid。structured 走向结构化表 SQL 分析，unstructured 走向文档检索问答，hybrid 两者都做
        top_k: 非结构化检索返回的片段数量，默认 6
    """
    try:
        kb_ids = [part.strip() for part in knowledge_base_ids.split(",") if part.strip()]
        result = datarag_analyze_raw(question, kb_ids or None, mode=mode, top_k=top_k)
        return _dumps(_compact_analysis(result))
    except Exception as exc:  # noqa: BLE001
        logging.error("datarag_analyze failed: %s", exc)
        return f"DataRAG 分析失败: {exc}"


@tool
def datarag_sql(knowledge_base_id: str, sql: str, max_rows: int = 100) -> str:
    """在 DataRAG 知识库的结构化表上执行只读 SQL，返回列名与结果行。

    Args:
        knowledge_base_id: 知识库 ID
        sql: 只读 SELECT 语句，只能引用该知识库内的结构化表
        max_rows: 最多返回行数，默认 100
    """
    try:
        return _dumps(datarag_sql_raw(knowledge_base_id, sql, max_rows=max_rows))
    except Exception as exc:  # noqa: BLE001
        logging.error("datarag_sql failed: %s", exc)
        return f"DataRAG SQL 查询失败: {exc}"


@tool
def datarag_pandas(
    knowledge_base_id: str,
    table: str,
    operation: str,
    params_json: str = "{}",
) -> str:
    """对 DataRAG 知识库中的结构化表执行受控 Pandas 操作。

    Args:
        knowledge_base_id: 知识库 ID
        table: 结构化表 ID、显示名或物理表名
        operation: describe | aggregate | filter | sort | value_counts | correlation | trend | top_n
        params_json: JSON 字符串形式的操作参数（例如 {"by": "device_model", "metrics": {"count": "count"}}）
    """
    try:
        params = json.loads(params_json) if params_json else {}
        if not isinstance(params, dict):
            return "DataRAG Pandas 参数错误: params_json 必须是 JSON 对象"
        return _dumps(datarag_pandas_raw(knowledge_base_id, table, operation, params))
    except Exception as exc:  # noqa: BLE001
        logging.error("datarag_pandas failed: %s", exc)
        return f"DataRAG Pandas 操作失败: {exc}"


__all__ = [
    "DataRagError",
    "datarag_list_knowledge_bases",
    "datarag_list_tables",
    "datarag_analyze",
    "datarag_sql",
    "datarag_pandas",
    "datarag_list_knowledge_bases_raw",
    "datarag_list_tables_raw",
    "datarag_analyze_raw",
    "datarag_sql_raw",
    "datarag_pandas_raw",
    "resolve_kb_ids",
]
