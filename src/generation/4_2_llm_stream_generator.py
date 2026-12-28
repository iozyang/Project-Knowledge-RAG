"""Stream only the answer field of the grounded JSON response."""

import importlib
import re
import time

from pydantic_core import from_json

from src.generation.model_client import client


generator = importlib.import_module("src.generation.4_!_llm_generator")


class IncompleteAnswerError(ValueError):
    """The provider did not finish a valid grounded answer."""


def partial_answer(raw_text):
    # The response is bounded by the shared generation token limit. Parsing its
    # prefix handles JSON escapes, split Unicode and arbitrary field order.
    try:
        data = from_json(
            generator.answer_json_text(raw_text), allow_partial="trailing-strings"
        )
    except ValueError:
        return ""
    answer = data.get("answer") if isinstance(data, dict) else None
    return answer.strip() if isinstance(answer, str) else ""


async def generate_answer_stream(question, contexts, *, model=None, original_question=None):
    """Yield ('delta', {'text': ...}) events followed by one ('done', result)."""
    request = generator.generation_request(question, contexts, model, original_question=original_question)
    start = time.perf_counter()
    stream = await client.chat.completions.create(
        **request, stream=True, stream_options={"include_usage": True}
    )
    raw_text = emitted = ""
    usage = finish_reason = None
    async with stream:
        async for chunk in stream:
            # The usage-only trailer can arrive after the stop chunk.
            if chunk.usage is not None:
                usage = chunk.usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish_reason = choice.finish_reason or finish_reason
            if not choice.delta.content:
                continue
            raw_text += choice.delta.content
            answer = partial_answer(raw_text)
            if len(answer) > len(emitted) and answer.startswith(emitted):
                delta = answer[len(emitted):]
                emitted = answer
                yield "delta", {"text": delta}

    result = generator.generation_result(
        request["model"], raw_text, usage, (time.perf_counter() - start) * 1000
    )
    # Never commit truncated JSON or expose the raw-response fallback as text.
    if (finish_reason != "stop" or not result["parse_success"]
            or not emitted or result["answer"] != emitted):
        raise IncompleteAnswerError("模型未返回完整的回答，请重试。")

    # Keep the citation list tied to this turn's inline references and sources.
    valid = {f"S{i}" for i in range(1, len(contexts) + 1)}
    inline = re.findall(r"\[(S\d+)\]", emitted)
    result["citations"] = list(dict.fromkeys(ref for ref in inline if ref in valid))
    yield "done", result
