#!/usr/bin/env python3
"""一个不依赖外部 API 的 RAG 流程演示。

本脚本用关键词重叠模拟向量检索，用抽取式拼接模拟生成，
目的是展示 RAG 的“分块 -> 检索 -> 组装答案 -> 输出引用”流程，
而不是实现生产级向量数据库或大模型。
"""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass
from typing import Iterable


DOCUMENTS = [
    {
        "title": "课程作业说明",
        "content": (
            "作业提交前需要填写姓名、学号和班级。提交物可以是公开仓库链接，"
            "也可以按教师要求导出 PDF。仓库中不得包含 API Key、个人隐私或未经授权的资料。"
            "提交前应运行示例程序，并在作业报告中记录运行结果与个人反思。"
        ),
    },
    {
        "title": "RAG 基本流程",
        "content": (
            "RAG 的离线阶段包括文档解析、清洗、分块、向量化和入库。"
            "在线阶段包括问题理解、检索、重排序、上下文组装、大模型生成和引用校验。"
            "检索质量会直接影响最终答案，因此排查问题时应先查看召回的片段，再检查生成提示词。"
        ),
    },
    {
        "title": "Agent 风险控制",
        "content": (
            "Agent 应设置最大执行轮次、超时和预算上限，避免无限循环和成本失控。"
            "工具应遵循最小权限原则，删除、发送和支付等高风险操作必须由用户确认。"
            "系统还应记录工具调用的参数、耗时和结果，便于审计和故障排查。"
        ),
    },
    {
        "title": "模型评估",
        "content": (
            "评估集应覆盖常见问题、边界问题、无法回答的问题和安全问题。"
            "RAG 评估要分别检查检索召回率和生成忠实度。"
            "只看最终答案，容易把检索失败和生成失败混在一起，难以定位优化方向。"
        ),
    },
]


@dataclass(frozen=True)
class Chunk:
    """知识库中的一个文本块。"""

    chunk_id: str
    source: str
    text: str


def split_into_sentences(text: str) -> list[str]:
    """按中文句号、问号和感叹号切分句子，并保留非空片段。"""

    sentences = re.split(r"(?<=[。！？!?])", text)
    return [sentence.strip() for sentence in sentences if sentence.strip()]


def build_chunks(documents: Iterable[dict[str, str]]) -> list[Chunk]:
    """把相邻句子组成小块。

    真实系统通常还会考虑标题层级、token 长度和重叠窗口。
    这里使用短文档和两句子分块，既保留局部语义，也便于观察检索过程。
    """

    chunks: list[Chunk] = []
    for doc_index, document in enumerate(documents, start=1):
        sentences = split_into_sentences(document["content"])
        for chunk_index, start in enumerate(range(0, len(sentences), 2), start=1):
            text = "".join(sentences[start : start + 2])
            chunks.append(
                Chunk(
                    chunk_id=f"doc{doc_index}-chunk{chunk_index}",
                    source=document["title"],
                    text=text,
                )
            )
    return chunks


def tokenize(text: str) -> set[str]:
    """生成英文词和中文二元组，作为轻量级检索特征。"""

    normalized = text.lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9_]+", normalized))

    for run in re.findall(r"[\u4e00-\u9fff]+", normalized):
        if len(run) == 1:
            tokens.add(run)
        else:
            tokens.update(run[index : index + 2] for index in range(len(run) - 1))

    return tokens


def relevance_score(query: str, chunk: Chunk) -> float:
    """计算查询与文本块的简单相关性分数。"""

    query_tokens = tokenize(query)
    # 标题也参与检索，避免正文省略主题词时丢失明显相关的文档。
    chunk_tokens = tokenize(f"{chunk.source} {chunk.text}")
    if not query_tokens or not chunk_tokens:
        return 0.0

    overlap = query_tokens & chunk_tokens
    # 用余弦形式做归一化，避免长文本仅靠长度获得优势。
    score = len(overlap) / math.sqrt(len(query_tokens) * len(chunk_tokens))

    # 完整查询词出现在片段中时给予额外加权。
    if query.strip() and query.strip() in chunk.text:
        score += 0.5

    # 同一来源中的相邻句子常共同构成答案，保留轻微来源偏好。
    return score


def retrieve(query: str, chunks: list[Chunk], top_k: int = 3) -> list[tuple[Chunk, float]]:
    """返回相关性最高的 top_k 个片段。"""

    scored = [(chunk, relevance_score(query, chunk)) for chunk in chunks]
    scored = [item for item in scored if item[1] > 0]
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


def compose_answer(query: str, results: list[tuple[Chunk, float]]) -> str:
    """用检索片段组装抽取式答案。

    这里不调用大模型，只把高相关句子整理成答案，并附来源编号。
    真实 RAG 会把同样的片段交给生成模型，并要求模型标注引用。
    """

    if not results:
        return "根据现有资料无法确定。"

    lines = [f"问题：{query}", "", "参考结论："]
    for index, (chunk, _score) in enumerate(results, start=1):
        lines.append(f"{index}. {chunk.text} [来源 {index}]")

    lines.extend(
        [
            "",
            "来源：",
            *[
                f"[{index}] {chunk.source} / {chunk.chunk_id}"
                for index, (chunk, _score) in enumerate(results, start=1)
            ],
        ]
    )
    return "\n".join(lines)


def run(query: str, chunks: list[Chunk]) -> None:
    """执行一次检索问答并打印过程。"""

    print("=" * 72)
    results = retrieve(query, chunks, top_k=3)

    print("检索结果：")
    if not results:
        print("  （没有召回相关片段）")
    for rank, (chunk, score) in enumerate(results, start=1):
        print(f"  {rank}. score={score:.3f} | {chunk.source} | {chunk.text}")

    print()
    print(compose_answer(query, results))


def main() -> None:
    chunks = build_chunks(DOCUMENTS)
    default_questions = [
        "RAG 包含哪些阶段？",
        "提交作业前要检查什么？",
        "Agent 如何避免无限循环？",
        "今天食堂几点开门？",
    ]
    questions = sys.argv[1:] or default_questions

    print(f"知识库共 {len(DOCUMENTS)} 篇文档，切分为 {len(chunks)} 个片段。")
    for question in questions:
        run(question, chunks)


if __name__ == "__main__":
    main()
