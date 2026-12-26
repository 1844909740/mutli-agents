"""DataRAG knowledge-base data analysis endpoints."""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.tools.datarag_tool import (
    datarag_analyze_raw,
    datarag_list_knowledge_bases_raw,
    datarag_list_tables_raw,
    datarag_pandas_raw,
    datarag_sql_raw,
)

router = APIRouter(prefix="/api/datarag")


class DataRagAnalyzeRequest(BaseModel):
    question: str
    knowledge_base_ids: List[str] = Field(default_factory=list)
    mode: str = "auto"
    top_k: int = 6


class DataRagSQLRequest(BaseModel):
    knowledge_base_id: str
    sql: str
    max_rows: int = 100


class DataRagPandasRequest(BaseModel):
    knowledge_base_id: str
    table: str
    operation: str
    params: Dict[str, Any] = Field(default_factory=dict)


@router.get("/knowledge-bases")
async def datarag_knowledge_bases():
    """列出 DataRAG 中可访问的知识库（数据集）"""
    try:
        return {"success": True, "data": datarag_list_knowledge_bases_raw()}
    except Exception as exc:
        logging.error(f"获取 DataRAG 知识库列表失败: {exc}")
        return {"success": False, "error": str(exc)}


@router.get("/knowledge-bases/{kb_id}/tables")
async def datarag_knowledge_base_tables(kb_id: str):
    """列出 DataRAG 知识库中的结构化数据表"""
    try:
        return {"success": True, "data": datarag_list_tables_raw(kb_id)}
    except Exception as exc:
        logging.error(f"获取 DataRAG 结构化表失败: {exc}")
        return {"success": False, "error": str(exc)}


@router.post("/analyze")
async def datarag_analyze_api(body: DataRagAnalyzeRequest):
    """基于 DataRAG 知识库的智能分析（结构化 SQL / 文档 RAG / 混合）"""
    try:
        result = datarag_analyze_raw(
            question=body.question,
            knowledge_base_ids=body.knowledge_base_ids or None,
            mode=body.mode,
            top_k=body.top_k,
        )
        return {"success": True, "data": result}
    except Exception as exc:
        logging.error(f"DataRAG 分析失败: {exc}")
        return {"success": False, "error": str(exc)}


@router.post("/sql")
async def datarag_sql_api(body: DataRagSQLRequest):
    """在 DataRAG 知识库结构化表上执行只读 SQL"""
    try:
        result = datarag_sql_raw(body.knowledge_base_id, body.sql, max_rows=body.max_rows)
        return {"success": True, "data": result}
    except Exception as exc:
        logging.error(f"DataRAG SQL 查询失败: {exc}")
        return {"success": False, "error": str(exc)}


@router.post("/pandas")
async def datarag_pandas_api(body: DataRagPandasRequest):
    """对 DataRAG 知识库结构化表执行受控 Pandas 操作"""
    try:
        result = datarag_pandas_raw(
            body.knowledge_base_id, body.table, body.operation, body.params
        )
        return {"success": True, "data": result}
    except Exception as exc:
        logging.error(f"DataRAG Pandas 操作失败: {exc}")
        return {"success": False, "error": str(exc)}
