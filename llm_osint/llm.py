from langchain_openai import ChatOpenAI
from langchain_core.language_models.chat_models import BaseChatModel

LLMModel = BaseChatModel

# GPT-5-era models run on the Responses API and reject a custom `temperature`
# and `stop` sequences, so neither is set here (the tool-calling agent in
# web_agent.py drives the model with native function calling, not stop tokens).
#
# Set "model" to an OpenAI model (needs OPENAI_API_KEY) or to a Gemini model whose
# name starts with "gemini" (needs GOOGLE_API_KEY), e.g. "gemini-3.1-flash-lite".
default_fast_llm_options = dict(model="gpt-5.4-mini", request_timeout=120, max_retries=10)
default_llm_options = dict(model="gpt-5.5", request_timeout=120, max_retries=10)


def is_gemini(model_name: str) -> bool:
    return model_name.lower().startswith(("gemini", "models/gemini"))


def get_llm(model: str, request_timeout: float = 120, max_retries: int = 10, **kwargs) -> LLMModel:
    """Build a chat model, picking the provider from the model name."""
    if is_gemini(model):
        # Imported lazily so OpenAI-only setups don't need the Gemini package.
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model, timeout=request_timeout, max_retries=max_retries, **kwargs)
    return ChatOpenAI(model=model, request_timeout=request_timeout, max_retries=max_retries, **kwargs)


def get_default_fast_llm() -> LLMModel:
    return get_llm(**default_fast_llm_options)


def get_default_llm() -> LLMModel:
    return get_llm(**default_llm_options)
