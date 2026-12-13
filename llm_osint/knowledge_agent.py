from typing import List, Callable, Optional

from langchain_classic.agents import AgentExecutor
from llm_osint import knowledge_agent_constants, llm


def _to_text(output) -> str:
    # Gemini 3.x replies with a list of content blocks instead of a plain string.
    if isinstance(output, list):
        return "".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in output
            if not isinstance(block, dict) or block.get("type", "text") == "text"
        )
    return str(output)


# What LangChain puts in place of the answer when an agent runs out of steps or time
STOPPED_PREFIX = "Agent stopped due to"
MAX_FINDINGS_CHARS = 60_000

WRITE_UP_PROMPT = """You were researching on the web with search and webpage-reading tools, and ran out of steps
before writing your answer. Here is the task, then every tool call you made and what it returned.

Task:
{task}

Tool calls and results:
{findings}

Now write the answer to the task using only the information in these results. Be thorough, list every relevant
detail, and say where each one came from (the link or the search). Don't call any tools."""


def write_up_from_steps(task: str, steps, model: Optional[llm.LLMModel] = None) -> str:
    """Write the agent's answer from its tool calls, for when it stopped before writing one."""
    findings = "\n\n".join(
        f"### {action.tool}: {action.tool_input}\n{observation}" for action, observation in steps
    )
    if not findings.strip():
        return ""
    findings = findings[-MAX_FINDINGS_CHARS:]  # keep the latest results if there are too many
    model = model or llm.get_default_llm()
    return _to_text(model.invoke(WRITE_UP_PROMPT.format(task=task, findings=findings)).content)


def run_chain_with_retries(agent_chain: AgentExecutor, retries: int, **agent_run_kwargs) -> str:
    exception = None
    for _ in range(retries):
        try:
            result = agent_chain.invoke(agent_run_kwargs)
            output = result["output"] if isinstance(result, dict) else result
            text = _to_text(output)
            if text.strip().startswith(STOPPED_PREFIX) and isinstance(result, dict):
                # Out of steps: LangChain dropped the findings, so write them up from the tool results
                print(f"{text.strip()} Writing up the findings from {len(result.get('intermediate_steps', []))} tool calls.")
                text = write_up_from_steps(str(agent_run_kwargs.get("input", "")), result.get("intermediate_steps", []))
            if not text.strip():
                # Some models (e.g. Gemini flash-lite) occasionally end with an empty reply; retry.
                raise ValueError("Agent returned an empty answer")
            return text
        except Exception as e:
            exception = e
    raise exception


def run_knowledge_agent(
    gather_prompt: str,
    build_web_agent_func: Callable[[], AgentExecutor],
    deep_dive_topics: int,
    deep_dive_rounds: int,
    retries: Optional[int] = 3,
    model: Optional[llm.LLMModel] = None,
    **prompt_args
) -> List[str]:
    if model is None:
        model = llm.get_default_llm()
    initial_agent_chain = build_web_agent_func()
    initial_info_chunk = run_chain_with_retries(
        initial_agent_chain,
        retries,
        input=knowledge_agent_constants.INITIAL_WEB_AGENT_PROMPT.format(gather_prompt=gather_prompt),
    )
    knowledge_chunks = [initial_info_chunk]
    for _ in range(deep_dive_rounds):
        round_knowlege = "\n\n".join(knowledge_chunks)
        deep_dive_area_prompt = knowledge_agent_constants.DEEP_DIVE_LIST_PROMPT.format(
            num_topics=deep_dive_topics, gather_prompt=gather_prompt, current_knowlege=round_knowlege, **prompt_args
        )
        deep_dive_list = str(model.invoke(deep_dive_area_prompt).text)
        try:
            deep_dive_areas = [v.split(". ", 1)[1] for v in deep_dive_list.strip().split("\n")]
        except IndexError:
            print("Failed to parse topics", deep_dive_list)
            break
        for deep_dive_topic in deep_dive_areas:
            deep_dive_web_agent_prompt = knowledge_agent_constants.DEEP_DIVE_WEB_AGENT_PROMPT.format(
                gather_prompt=gather_prompt,
                current_knowlege=round_knowlege,
                deep_dive_topic=deep_dive_topic,
            )
            agent_chain = build_web_agent_func()
            info_chunk = run_chain_with_retries(
                agent_chain,
                retries,
                input=deep_dive_web_agent_prompt,
            )
            knowledge_chunks.append(info_chunk)
    return knowledge_chunks
