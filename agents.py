import os
import time

import openai
from langchain.agents import create_agent
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from tools import web_search , scrape_url 
from dotenv import load_dotenv

load_dotenv()

#model_ setup (Groq's OpenAI-compatible API - free tier)
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
if not GROQ_API_KEY:
    raise RuntimeError(
        "GROQ_API_KEY is missing. Create a free key at https://console.groq.com/keys "
        "and add it to your .env file as GROQ_API_KEY=..."
    )

# Groq's free tier has a low tokens-per-minute limit (8K TPM on gpt-oss-120b),
# so retry generously on 429s and keep generations short.
def _build_llm(**kwargs):
    return ChatOpenAI(
        model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        temperature=kwargs.pop("temperature", 0),
        base_url="https://api.groq.com/openai/v1",
        api_key=GROQ_API_KEY,
        max_retries=10,
        timeout=120,
        reasoning_effort="low",
        **kwargs,
    )

# Used by the tool-calling agents (short outputs).
# A small temperature keeps retries from reproducing the exact same malformed tool call.
agent_llm = _build_llm(max_tokens=1200, temperature=0.3)

# Used by the writer/critic chains (report length)
llm = _build_llm(max_tokens=3000)


def _is_retryable(exc: Exception) -> bool:
    """Groq's gpt-oss sometimes emits a malformed tool call (HTTP 400 tool_use_failed)."""
    if isinstance(exc, openai.BadRequestError):
        return "tool_use_failed" in str(exc)
    return isinstance(
        exc,
        (openai.RateLimitError, openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError),
    )


def invoke_with_retry(runnable, payload: dict, attempts: int = 5, base_delay: float = 2.0):
    """Invoke an agent/chain, retrying transient Groq errors with exponential backoff."""
    for attempt in range(1, attempts + 1):
        try:
            return runnable.invoke(payload)
        except Exception as exc:
            if attempt == attempts or not _is_retryable(exc):
                raise
            delay = min(base_delay * (2 ** (attempt - 1)), 20)
            reason = type(exc).__name__
            if "tool_use_failed" in str(exc):
                reason = "malformed tool call from model"
            print(f"[retry {attempt}/{attempts - 1}] {reason}; waiting {delay:.0f}s...")
            time.sleep(delay)


#1st_agent 
def build_search_agent():
    return create_agent(
        model = agent_llm,
        tools= [web_search],
        system_prompt=(
            "You are a research search assistant. Call web_search once, then reply with a "
            "short bullet list of the results (title, URL, snippet). Do not write a report."
        ),
    )

#2nd_agent 

def build_reader_agent():
    return create_agent(
        model = agent_llm,
        tools = [scrape_url],
    )


#writer_chain 

writer_prompt = ChatPromptTemplate.from_messages([
    ("system", "You are an expert research writer. Write clear, structured and insightful reports."),
    ("human", """Write a detailed research report on the topic below.

Topic: {topic}

Research Gathered:
{research}

Structure the report as:
- Introduction
- Key Findings (minimum 3 well-explained points)
- Conclusion
- Sources (list all URLs found in the research)

Be detailed, factual and professional."""),
])

writer_chain = writer_prompt | llm | StrOutputParser()

#critic_chain 

critic_prompt = ChatPromptTemplate.from_messages([
     ("system", "You are a sharp and constructive research critic. Be honest and specific."),
    ("human", """Review the research report below and evaluate it strictly.

Report:
{report}

Respond in this exact format:

Score: X/10

Strengths:
- ...
- ...

Areas to Improve:
- ...
- ...

One line verdict:
..."""),
])

critic_chain = critic_prompt | llm | StrOutputParser()