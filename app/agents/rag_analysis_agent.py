from strands import Agent, tool
from app.models.LLM_model import ModelInstances
from app.prompt.rag_analysis_prompt import rag_analysis_prompt
from app.tools.datarag_tool import (
    datarag_analyze,
    datarag_list_knowledge_bases,
    datarag_list_tables,
    datarag_pandas,
    datarag_sql,
)


@tool
def rag_analysis_agent(query: str) -> str:
    """
    基于 DataRAG 知识库的数据分析专家：可对已入库文档与结构化表格进行问答、检索分析、统计聚合与 SQL/Pandas 分析。

    Args:
        query: 用户的数据分析问题或请求

    Returns:
        基于知识库真实数据的分析结果、表格与引用来源，或错误说明
    """
    formatted_query = (
        f"请基于 DataRAG 知识库回答以下数据分析问题，必要时先查看知识库与结构化表：{query}"
    )

    try:
        analysis_agent = Agent(
            system_prompt=rag_analysis_prompt,
            model=ModelInstances.LEADER_MODEL,
            tools=[
                datarag_list_knowledge_bases,
                datarag_list_tables,
                datarag_analyze,
                datarag_sql,
                datarag_pandas,
            ],
        )
        agent_response = analysis_agent(formatted_query)
        text_response = str(agent_response).strip()
        if text_response:
            return text_response
        return "数据分析完成，但模型未返回内容"
    except Exception as e:
        error_msg = f"DataRAG 数据分析出错: {str(e)}"
        print(error_msg)
        return error_msg
