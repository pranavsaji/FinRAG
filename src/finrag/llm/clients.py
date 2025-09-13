# src/finrag/llm/clients.py
import os
from openai import OpenAI
from ..config import settings

def groq_client() -> OpenAI:
    api = settings.groq_api_key
    if not api: raise RuntimeError("Missing GROQ_API_KEY")
    return OpenAI(api_key=api, base_url=settings.groq_base_url)

def openai_client() -> OpenAI:
    api = settings.openai_api_key
    if not api: raise RuntimeError("Missing OPENAI_API_KEY")
    return OpenAI(api_key=api)
