"""
$ python examples\person_lookup.py "Jeff Bezos"
$ python examples\person_lookup.py "Jeff Bezos" --model gemini-3.1-flash-lite --fast-model gemini-3.1-flash-lite
"""
import re
from llm_osint.tools.search import get_search_tool
from llm_osint.tools.read_link import get_read_link_tool
from llm_osint import knowledge_agent, web_agent, cache_utils, llm

SCRAPING_INSTRUCTIONS = """
For example
- name:
- location:
- age:
- job title:
- projects:
- hobbies:
- people they know:
- common activities:
- interesting personal links:
- key dates:
- coworkers:
- friends:
"""

GATHER_PROMPT = """
Learn as much as possible about {name} like their job, hobbies, common daily activites, friends, social media, interests, personality traits, preferences, and aspirations.
"""

ASK_PROMPT = """
Given these details about {name}.

---
{internet_content}
---

{question}
"""


def build_web_agent(name):
    tools = [get_search_tool(), get_read_link_tool(name=name, example_instructions=SCRAPING_INSTRUCTIONS)]
    return web_agent.build_web_agent(tools)


@cache_utils.cache_func
def fetch_internet_content(name) -> str:
    knowlege_chunks = knowledge_agent.run_knowledge_agent(
        GATHER_PROMPT.format(name=name),
        build_web_agent_func=lambda: build_web_agent(name),
        deep_dive_topics=10,
        deep_dive_rounds=2,
        name=name,
    )
    return "\n\n".join(knowlege_chunks)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("--ask")
    parser.add_argument("--model", help="main model, e.g. gpt-5.5 or gemini-3.1-flash-lite (Gemini needs GOOGLE_API_KEY)")
    parser.add_argument("--fast-model", help="page-summarizing model, e.g. gpt-5.4-mini or gemini-3.1-flash-lite")
    args = parser.parse_args()

    if args.model:
        llm.default_llm_options["model"] = args.model
    if args.fast_model:
        llm.default_fast_llm_options["model"] = args.fast_model

    fn = re.sub(r"[^\w]", "", args.name).lower() + ".txt"

    content = fetch_internet_content(args.name)
    with open(fn, "w") as f:
        f.write(content)

    if args.ask:
        model = llm.get_default_llm()
        print(model.invoke(ASK_PROMPT.format(name=args.name, internet_content=content, question=args.ask)).text)
