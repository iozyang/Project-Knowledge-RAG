import json
import re
import time

from src.generation.model_client import client, configured_model


# ============================================================
# G1.1 Grounded Prompt
# 与 E3.1 保持一致
# ============================================================

G1_1_SYSTEM_PROMPT = """
你是一个软件项目知识问答助手。

请根据提供的 Context 回答 Question，并遵守以下规则：

1. 只使用 Context 明确支持的信息，不使用外部知识，
   不自行补充或推测。

2. 优先回答 Context 能明确支持的内容。
   如果问题包含多个部分，应回答其中有证据支持的部分。
   只有当 Context 对问题的核心信息完全没有证据时，
   才回答“根据现有资料无法确定。”
   不要因为部分信息缺失而拒绝整个问题。

3. 如果 Context 明确给出互相冲突的信息，
   同时说明不同口径及各自证据，不自行选择其中一个。

4. 每个关键事实都必须在 answer 正文中紧跟对应证据编号。
   例如：
   “后端使用 Spring Boot [S1]，前端使用 Vue [S2]。”

   citations 数组只汇总 answer 正文中实际使用过的证据编号，
   不能代替正文中的 [S1]、[S2]。

5. 只输出一个合法 JSON，
   不要输出 Markdown、解释或任何 JSON 之外的文字。

输出格式：

{
  "answer": "回答正文",
  "citations": ["S1", "S2"]
}

如果核心信息完全没有证据，则输出：

{
  "answer": "根据现有资料无法确定。",
  "citations": []
}
""".strip()

SYSTEM_PROMPT = """
你负责用提供的 Context 回答软件项目问题。以用户原话决定要回答哪些点，用补全后的检索问题解析其中的指代。

写作顺序

1. 第一段直接给结论。如果用户问多个子问题，按提问顺序拆成短段落或要点，每段集中解释一个问题。
2. 用户只问某个阶段时，到该阶段的产出为止。可以一句交代输入来自哪里。比如问检索阶段，写召回、融合、重排，说明输出哪些证据；只有用户也问接口或前端时，才解释 SSE、状态、事件名和页面交互。
3. 问组件是什么或怎么配合时，先讲各自负责什么、为什么要配合、在哪里合流。问到原理就用概念或步骤解释。只有用户明确要计算公式、SQL 或代码时，才展开公式、SQL 运算符、字段名、函数名等实现细节。
4. 默认用两三个短段落或要点，中文正文约 150–250 字。用户要求详细时，可以展开关键步骤和原因。用自己的话归纳，各段各讲一件事。同一个事实讲一次。每段仅引用直接支持它的资料，其他片段可以不用。

证据规则

- 只陈述 Context 明确支持的事实，每个关键事实后紧跟对应的 [S1] 等来源编号。
- 证据能支持部分子问题时，先回答有证据的部分，再交代具体缺失之处。核心信息完全没有证据时，回答「根据现有资料无法确定。」。
- 如果直接相关的证据有冲突，分别说明各自的说法和来源。

只返回一个合法 JSON 对象，形如 {"answer":"直接回答 [S1]","citations":["S1"]}。
answer 字段可用换行、加粗的小标题和列表。citations 只汇总正文实际使用的引用，完全无证据时为空数组。
""".strip()


# ============================================================
# Context 格式化
# ============================================================

def build_context_text(contexts):
    blocks = []

    for index, context in enumerate(
        contexts,
        start=1,
    ):
        source_id = f"S{index}"

        source = context.get(
            "source",
            "unknown",
        )

        heading_path = context.get(
            "heading_path",
            "",
        )

        content = context.get(
            "content",
            "",
        )

        block = [
            f"[{source_id}]",
            f"Source: {source}",
        ]

        if heading_path:
            block.append(
                f"Heading: {heading_path}"
            )

        block.append(
            f"Content:\n{content}"
        )

        blocks.append(
            "\n".join(block)
        )

    return "\n\n".join(blocks)


# ============================================================
# Citation 兜底提取
# ============================================================

def extract_citations(text):
    citations = re.findall(
        r"\bS\d+\b",
        text,
    )

    return list(
        dict.fromkeys(citations)
    )


# ============================================================
# JSON 解析
# ============================================================

def strip_json_fence(raw_text):
    text = raw_text.strip()

    if text.startswith("```"):
        text = re.sub(
            r"^```(?:json)?\s*",
            "",
            text,
        )

        text = re.sub(
            r"\s*```$",
            "",
            text,
        )

    return text


def answer_json_text(raw_text):
    """Escape literal control characters inside JSON strings, including a streamed prefix."""
    text = strip_json_fence(raw_text)
    normalized = []
    inside_string = escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif char == "\\" and inside_string:
            escaped = True
        elif char == '"':
            inside_string = not inside_string
        elif inside_string and ord(char) < 32:
            char = json.dumps(char)[1:-1]
        normalized.append(char)
    return "".join(normalized)


def parse_response(raw_text, *, repair_control_chars=True):
    text = answer_json_text(raw_text) if repair_control_chars else strip_json_fence(raw_text)
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            data = {}

        answer = str(
            data.get(
                "answer",
                "",
            )
        ).strip()

        citations = data.get(
            "citations",
            [],
        )

        if not isinstance(
            citations,
            list,
        ):
            citations = []

        citations = [
            str(citation).strip()
            for citation in citations
            if str(citation).strip()
        ]

        return {
            "answer": answer,
            "citations": citations,
            "parse_success": True,
        }

    except json.JSONDecodeError:
        return {
            "answer": raw_text.strip(),
            "citations": extract_citations(
                raw_text
            ),
            "parse_success": False,
        }


# ============================================================
# Generation
# ============================================================

def generation_request(question, contexts, model=None, *, original_question=None, system_prompt=SYSTEM_PROMPT):
    """Use identical evidence, prompt and sampling settings in both modes."""
    context_text = build_context_text(contexts)
    user_prompt = f"""
Question:

{question}

Context:

{context_text}
""".strip()
    if original_question and original_question != question:
        user_prompt = (
            f"Original user question:\n\n{original_question}\n\n"
            f"Resolved retrieval question:\n\n{question}\n\nContext:\n\n{context_text}"
        )
    if system_prompt == SYSTEM_PROMPT:
        user_prompt += (
            "\n\n根据证据直接回答用户实际问的事项。"
            "先说明各概念的职责和关系，再按用户要求的深度展开。"
            "已经说过的一步无需换句话再说。"
        )

    return {
        "model": configured_model() if model is None else model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
        "max_tokens": 800,
        "extra_body": {"enable_thinking": False},
    }


def generation_result(model, raw_text, usage, latency_ms, *, repair_control_chars=True):
    return {
        "model": model,
        **parse_response(raw_text, repair_control_chars=repair_control_chars),
        "latency_ms": round(latency_ms, 2),
        "input_tokens": usage.prompt_tokens if usage else None,
        "output_tokens": usage.completion_tokens if usage else None,
        "total_tokens": usage.total_tokens if usage else None,
        "raw_response": raw_text,
    }


async def generate_answer(question, contexts, *, model=None, original_question=None, system_prompt=SYSTEM_PROMPT):
    request = generation_request(
        question, contexts, model, original_question=original_question, system_prompt=system_prompt
    )
    start = time.perf_counter()
    response = await client.chat.completions.create(**request)
    latency_ms = (time.perf_counter() - start) * 1000
    raw_text = response.choices[0].message.content or ""
    return generation_result(
        request["model"], raw_text, response.usage, latency_ms,
        repair_control_chars=system_prompt != G1_1_SYSTEM_PROMPT,
    )
