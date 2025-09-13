# src/finrag/ui/streamlit_app.py
# --- bootstrap import path for `streamlit run src/...` ---
from pathlib import Path
import sys

HERE = Path(__file__).resolve()

# Try to detect the project root (folder that contains 'src' or 'patterns.yml')
CANDIDATES = []
if len(HERE.parents) >= 3:
    CANDIDATES.append(HERE.parents[2])   # repo root (../..)
if len(HERE.parents) >= 2:
    CANDIDATES.append(HERE.parents[1])   # .../src
CANDIDATES.append(Path.cwd())            # current working dir

ROOT = next((p for p in CANDIDATES if (p / "src").exists() or (p / "patterns.yml").exists()),
            CANDIDATES[0])
SRC = ROOT / "src"
for p in (SRC, ROOT):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

# ---------------- standard imports ----------------
import os
import json
import tempfile
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

# ---------------- app imports ----------------
from finrag.logging import init_logger
from finrag.config import settings
from finrag.parsing.settings import ParserSettings
from finrag.service.orchestrator import compute_pipeline
from finrag.utils.xl import find_sheet
from finrag.llm.clients import groq_client, openai_client
from finrag.llm.router import call_llm_safely, model_exists, list_models_safe


# ---------------- helpers ----------------
def resolve_patterns_file() -> Path:
    """Locate patterns.yml (prefer repo root)."""
    candidates = [
        ROOT / "patterns.yml",     # expected
        SRC / "patterns.yml",      # fallback
        Path.cwd() / "patterns.yml"
    ]
    for c in candidates:
        if c.exists():
            return c
    st.error(
        "patterns.yml not found. Looked in:\n" +
        "\n".join(str(c) for c in candidates)
    )
    st.stop()


def json_dumps_safe(obj) -> str:
    """Safe JSON dump that tolerates Paths, dataclasses, etc."""
    def _default(o):
        try:
            # dataclasses (e.g., Provenance) -> dict if possible
            from dataclasses import asdict, is_dataclass
            if is_dataclass(o):
                return asdict(o)
        except Exception:
            pass
        if isinstance(o, Path):
            return str(o)
        if isinstance(o, set):
            return list(o)
        # fallback to string
        return str(o)
    return json.dumps(obj, default=_default)


def build_autopins_from_factbox(fb: dict, pl_sheet: str | None, wc_sheet: str | None) -> dict:
    """
    Build an internal pin map automatically from the first candidate of each metric.
    This keeps the 'finals' logic intact without exposing any pin UI.
    """
    mapping = {
        "revenue": ("revenue_candidates", pl_sheet),
        "gross_profit": ("gross_profit_candidates", pl_sheet),
        "ebitda_reported": ("ebitda_reported_candidates", pl_sheet),
        "ebitda_adjusted": ("ebitda_adjusted_candidates", pl_sheet),
        "working_capital": ("working_capital_candidates", wc_sheet),
    }
    pins: dict = {}
    for key, (cand_key, sheet_name) in mapping.items():
        cands = fb.get(cand_key) or []
        if cands:
            chosen = dict(cands[0])  # first/best match
            chosen["sheet"] = sheet_name
            pins[key] = chosen
    return pins


# ---------------- app boot ----------------
load_dotenv(override=False)
log = init_logger()

st.set_page_config(page_title="Excel GraphRAG with Fact-Check + Groq/OpenAI", layout="wide")
st.title("📊 Excel GraphRAG with Fact-Check + Groq/OpenAI (Neo4j optional)")

# Provider selection
provider = st.radio("Provider:", ["Groq", "OpenAI"], horizontal=True)
st.caption(
    f"OPENAI_API_KEY: {'✅ set' if settings.openai_api_key else '❌ missing'}  •  "
    f"GROQ_API_KEY: {'✅ set' if settings.groq_api_key else '❌ missing'}"
)

# Model selection
try:
    client_for_models = groq_client() if provider == "Groq" else openai_client()
    catalog_ids = list_models_safe(client_for_models)
except Exception as e:
    catalog_ids, client_for_models = [], None
    st.info(f"(Model catalog fetch skipped: {e})")

defaults = (
    ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "mixtral-8x7b", "gemma-7b", "openai/gpt-oss-120b"]
    if provider == "Groq"
    else ["gpt-5-nano", "gpt-5-mini", "gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"]
)
choices = sorted(set(defaults + catalog_ids))

with st.expander("Model options", expanded=True):
    model_choice = st.selectbox("Select model:", choices, index=0)
    custom_model = st.text_input("Or type a custom model id:", placeholder="custom model id…")
    use_custom = st.checkbox("Use custom id")
    if use_custom and custom_model.strip():
        model_choice = custom_model.strip()

endpoint_pref = st.radio(
    "Endpoint (use Auto unless you know you must force one):",
    ["Auto", "Responses", "Chat Completions"],
    index=0,
    horizontal=True
)
endpoint_pref = {"Auto": "Auto", "Responses": "Responses", "Chat Completions": "Chat"}[endpoint_pref]

# Chat history
if "messages" not in st.session_state:
    st.session_state.messages = []

# Upload
uploaded_files = st.file_uploader("Upload Excel files", type=["xlsx"], accept_multiple_files=True)

if uploaded_files:
    with tempfile.TemporaryDirectory() as tmpdir:
        # Save uploads to temp
        wb_paths = []
        for f in uploaded_files:
            p = Path(tmpdir) / f.name
            p.write_bytes(f.getbuffer())
            wb_paths.append(p)
        st.success(f"Uploaded {len(wb_paths)} file(s) ✅")

        # Discover sheet names from first workbook
        xls = pd.ExcelFile(str(wb_paths[0]))
        pl_name = find_sheet(xls.sheet_names, "P&L Statement")
        qoe_name = find_sheet(xls.sheet_names, "Quality of Earnings")
        wc_name = find_sheet(xls.sheet_names, "Working Capital")

        # Session-scoped internal pins (hidden from UI)
        ds_key = wb_paths[0].name
        if "pins" not in st.session_state:
            st.session_state.pins = {}
        pins = st.session_state.pins.get(ds_key, {})

        # Resolve patterns.yml (repo root)
        PATTERNS_FILE = resolve_patterns_file()

        # -------- Pass 1: parse + build factbox (no pins yet) --------
        settings_ui = ParserSettings(outdir=Path(tmpdir))
        summary, factbox, finals_pass1 = compute_pipeline(
            xlsx_paths=wb_paths,
            parser_settings=settings_ui,
            sheet_names=(pl_name, qoe_name, wc_name),
            pins=pins,
            patterns_path=PATTERNS_FILE
        )

        st.write("### 📑 Parsed Tables Summary")
        st.dataframe(summary, width="stretch")

        st.write("### 📊 Auto-Computed Metrics (Fact Check)")
        st.json(factbox)

        # -------- Build internal pins automatically from first/best candidates --------
        if not pins:
            pins = build_autopins_from_factbox(factbox, pl_name, wc_name)
            st.session_state.pins[ds_key] = pins  # persist for this dataset

        # -------- Pass 2: recompute 'finals' using auto pins as source of truth --------
        _, _, finals = compute_pipeline(
            xlsx_paths=wb_paths,
            parser_settings=settings_ui,
            sheet_names=(pl_name, qoe_name, wc_name),
            pins=pins,
            patterns_path=PATTERNS_FILE
        )

        st.success("✅ Final answers use **auto-selected series** from the uploaded tables (shown below).")
        st.json(finals)

        # -------------------- Chat UI --------------------
        st.subheader("💬 Conversation with your financial data")
        for msg in st.session_state.messages:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

        if q := st.chat_input("Ask a question:"):
            st.session_state.messages.append({"role": "user", "content": q})

            # Priorities: finals (auto-selected) > factbox (derived)
            sys_prompt = (
                "You are a meticulous financial analyst. Priorities: "
                "(1) The auto-selected normalized series below (source of truth), "
                "(2) The derived factbox for cross-check. "
                "If numbers disagree, surface both and prefer the normalized series. "
                "Never infer beyond provided numbers. Show formulas briefly; do not round unless the user asks."
            )

            convo = [{"role": "system", "content": sys_prompt}]
            convo.extend(st.session_state.messages)

            # Structured context (no mention of pins)
            convo.append({"role": "user", "content": f"Normalized series (source of truth):\n{json_dumps_safe(finals)}"})
            convo.append({"role": "user", "content": f"Derived factbox (for reference):\n{json_dumps_safe(factbox)}"})

            # Model client
            try:
                client = groq_client() if provider == "Groq" else openai_client()
            except Exception as e:
                answer = f"Client init failed: {e}"
                st.session_state.messages.append({"role": "assistant", "content": answer})
                with st.chat_message("assistant"):
                    st.markdown(answer)
                st.stop()

            # Optional preflight: model existence
            exists, errtxt = model_exists(client, model_choice)
            if not exists and provider == "OpenAI":
                st.warning(f"Model `{model_choice}` not found or not permitted. Proceeding may fail. Detail: {errtxt}")

            # Temperature rule: GPT-5 supports default only
            temp = 1.0 if model_choice.lower().startswith("gpt-5") else 0.2

            try:
                text, route = call_llm_safely(
                    client,
                    model_choice,
                    convo,
                    endpoint_pref=endpoint_pref,
                    max_tokens=2500,
                    temperature=temp,
                )
                answer = text + f"\n\n_(Endpoint route: {route})_"
            except Exception as e:
                answer = f"Model call failed: {e}"

            st.session_state.messages.append({"role": "assistant", "content": answer})
            with st.chat_message("assistant"):
                st.markdown(answer)


# # src/finrag/ui/streamlit_app.py
# # --- bootstrap import path for `streamlit run src/...` ---
# from pathlib import Path
# import sys

# HERE = Path(__file__).resolve()

# # Try to detect the project root (folder that contains 'src' or 'patterns.yml')
# CANDIDATES = []
# # e.g., .../finrag/ (repo root)
# if len(HERE.parents) >= 3:
#     CANDIDATES.append(HERE.parents[2])
# # e.g., .../finrag/src/
# if len(HERE.parents) >= 2:
#     CANDIDATES.append(HERE.parents[1])
# # current working dir (useful when launching from repo root)
# CANDIDATES.append(Path.cwd())

# ROOT = next((p for p in CANDIDATES if (p / "src").exists() or (p / "patterns.yml").exists()), CANDIDATES[0])
# SRC = ROOT / "src"
# for p in (SRC, ROOT):
#     if p.exists() and str(p) not in sys.path:
#         sys.path.insert(0, str(p))

# # ---------------- standard imports ----------------
# import os
# import re
# import json
# import tempfile
# import pandas as pd
# import streamlit as st
# from dotenv import load_dotenv

# # ---------------- app imports (now resolvable) ----------------
# from finrag.logging import init_logger
# from finrag.config import settings
# from finrag.parsing.settings import ParserSettings
# from finrag.service.orchestrator import compute_pipeline
# from finrag.utils.xl import find_sheet
# from finrag.llm.clients import groq_client, openai_client
# from finrag.llm.router import call_llm_safely, model_exists, list_models_safe

# # ---------------- helpers ----------------
# def resolve_patterns_file() -> Path:
#     """
#     Locate patterns.yml (prefer repo root), with safe fallbacks.
#     You said patterns.yml is at the repo root.
#     """
#     candidates = [
#         ROOT / "patterns.yml",     # repo root (expected)
#         SRC / "patterns.yml",      # src/patterns.yml (fallback)
#         Path.cwd() / "patterns.yml"
#     ]
#     for c in candidates:
#         if c.exists():
#             return c
#     st.error(
#         "patterns.yml not found. Looked in:\n" +
#         "\n".join(str(c) for c in candidates)
#     )
#     st.stop()

# def json_dumps_safe(obj) -> str:
#     """
#     Safe JSON dump that tolerates Paths, sets, tuples, etc.
#     (Shouldn't be necessary because orchestrator returns dicts,
#      but it's handy if that ever changes.)
#     """
#     def _default(o):
#         if isinstance(o, Path):
#             return str(o)
#         if isinstance(o, set):
#             return list(o)
#         return str(o)
#     return json.dumps(obj, default=_default)

# # ---------------- app boot ----------------
# load_dotenv(override=False)
# log = init_logger()

# st.set_page_config(page_title="Excel GraphRAG with Fact-Check + Groq/OpenAI", layout="wide")
# st.title("📊 Excel GraphRAG with Fact-Check + Groq/OpenAI (Neo4j optional)")

# # Provider selection
# provider = st.radio("Provider:", ["Groq", "OpenAI"], horizontal=True)
# st.caption(
#     f"OPENAI_API_KEY: {'✅ set' if settings.openai_api_key else '❌ missing'}  •  "
#     f"GROQ_API_KEY: {'✅ set' if settings.groq_api_key else '❌ missing'}"
# )

# # Model selection
# try:
#     client_for_models = groq_client() if provider == "Groq" else openai_client()
#     catalog_ids = list_models_safe(client_for_models)
# except Exception as e:
#     catalog_ids, client_for_models = [], None
#     st.info(f"(Model catalog fetch skipped: {e})")

# defaults = (
#     ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "mixtral-8x7b", "gemma-7b", "openai/gpt-oss-120b"]
#     if provider == "Groq"
#     else ["gpt-5-nano", "gpt-5-mini", "gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"]
# )
# choices = sorted(set(defaults + catalog_ids))

# with st.expander("Model options", expanded=True):
#     model_choice = st.selectbox("Select model:", choices, index=0)
#     custom_model = st.text_input("Or type a custom model id:", placeholder="custom model id…")
#     use_custom = st.checkbox("Use custom id")
#     if use_custom and custom_model.strip():
#         model_choice = custom_model.strip()

# endpoint_pref = st.radio(
#     "Endpoint (use Auto unless you know you must force one):",
#     ["Auto", "Responses", "Chat Completions"],
#     index=0,
#     horizontal=True
# )
# endpoint_pref = {"Auto": "Auto", "Responses": "Responses", "Chat Completions": "Chat"}[endpoint_pref]

# # Chat history
# if "messages" not in st.session_state:
#     st.session_state.messages = []

# # Upload
# uploaded_files = st.file_uploader("Upload Excel files", type=["xlsx"], accept_multiple_files=True)

# if uploaded_files:
#     with tempfile.TemporaryDirectory() as tmpdir:
#         # Save uploads to temp
#         wb_paths = []
#         for f in uploaded_files:
#             p = Path(tmpdir) / f.name
#             p.write_bytes(f.getbuffer())
#             wb_paths.append(p)
#         st.success(f"Uploaded {len(wb_paths)} file(s) ✅")

#         # Discover sheet names from first workbook
#         xls = pd.ExcelFile(str(wb_paths[0]))
#         pl_name = find_sheet(xls.sheet_names, "P&L Statement")
#         qoe_name = find_sheet(xls.sheet_names, "Quality of Earnings")
#         wc_name = find_sheet(xls.sheet_names, "Working Capital")

#         # Persist pins per dataset
#         ds_key = wb_paths[0].name
#         if "pins" not in st.session_state:
#             st.session_state.pins = {}
#         if ds_key not in st.session_state.pins:
#             st.session_state.pins[ds_key] = {}
#         pins = st.session_state.pins[ds_key]

#         # Resolve patterns.yml (repo root)
#         PATTERNS_FILE = resolve_patterns_file()

#         # Initial parse + metrics
#         settings_ui = ParserSettings(outdir=Path(tmpdir))
#         summary, factbox, finals = compute_pipeline(
#             xlsx_paths=wb_paths,
#             parser_settings=settings_ui,
#             sheet_names=(pl_name, qoe_name, wc_name),
#             pins=pins,
#             patterns_path=PATTERNS_FILE
#         )

#         st.write("### 📑 Parsed Tables Summary")
#         st.dataframe(summary, width="stretch")

#         st.write("### 📊 Auto-Computed Metrics (Fact Check)")
#         st.json(factbox)

#         # -------------------- Pinning UI --------------------
#         with st.expander("📌 Pin your table sources (final answers will use these)"):
#             def option_label(c):
#                 vals = ", ".join([str(round(x, 2)) for x in c.get("values", [])[:4]])
#                 return f"row={c['row']}, col={c['col']} | values: [{vals}]"

#             pin_specs = [
#                 ("revenue", "Revenue / Net sales", "revenue_candidates"),
#                 ("gross_profit", "Gross profit", "gross_profit_candidates"),
#                 ("ebitda_reported", "Reported EBITDA", "ebitda_reported_candidates"),
#                 ("ebitda_adjusted", "Adjusted EBITDA", "ebitda_adjusted_candidates"),
#                 ("working_capital", "Working capital", "working_capital_candidates"),
#             ]
#             for field, label, cand_key in pin_specs:
#                 cands = factbox.get(cand_key, [])
#                 if not cands:
#                     continue
#                 idx = st.selectbox(label, list(range(len(cands))), index=0, format_func=lambda i: option_label(cands[i]))
#                 chosen = {**cands[idx]}
#                 chosen["sheet"] = (wc_name if field == "working_capital" else pl_name)
#                 pins[field] = chosen

#         # Recompute finals with pins applied (source of truth)
#         _, _, finals = compute_pipeline(
#             xlsx_paths=wb_paths,
#             parser_settings=settings_ui,
#             sheet_names=(pl_name, qoe_name, wc_name),
#             pins=pins,
#             patterns_path=PATTERNS_FILE
#         )

#         st.success("✅ Final answers will use **pinned table values** (shown below).")
#         st.json(finals)

#         # -------------------- Chat UI --------------------
#         st.subheader("💬 Conversation with your financial data")
#         for msg in st.session_state.messages:
#             with st.chat_message(msg["role"]):
#                 st.markdown(msg["content"])

#         if q := st.chat_input("Ask a question:"):
#             st.session_state.messages.append({"role": "user", "content": q})

#             # Prompt priorities: finals (pins) > factbox (derived)
#             sys_prompt = (
#                 "You are a meticulous financial analyst. Priorities: "
#                 "(1) Pinned table series (source of truth), (2) Rendered table snippets if provided, "
#                 "(3) Factbox (derived). If sources disagree, show both and prefer Pins. "
#                 "Never infer beyond provided numbers. Show formulas briefly and round to 2 decimals."
#             )

#             convo = [{"role": "system", "content": sys_prompt}]
#             # Include the running chat history
#             convo.extend(st.session_state.messages)

#             # Include structured context
#             convo.append({"role": "user", "content": f"Pinned Table Series + Provenance:\n{json_dumps_safe(finals)}"})
#             convo.append({"role": "user", "content": f"Factbox (derived):\n{json_dumps_safe(factbox)}"})

#             # Model client
#             try:
#                 client = groq_client() if provider == "Groq" else openai_client()
#             except Exception as e:
#                 answer = f"Client init failed: {e}"
#                 st.session_state.messages.append({"role": "assistant", "content": answer})
#                 with st.chat_message("assistant"):
#                     st.markdown(answer)
#                 st.stop()

#             # Optional preflight: model existence
#             exists, errtxt = model_exists(client, model_choice)
#             if not exists and provider == "OpenAI":
#                 st.warning(f"Model `{model_choice}` not found or not permitted. Proceeding may fail. Detail: {errtxt}")

#             # Temperature rule: GPT-5 supports default only
#             temp = 1.0 if model_choice.lower().startswith("gpt-5") else 0.2

#             try:
#                 text, route = call_llm_safely(
#                     client,
#                     model_choice,
#                     convo,
#                     endpoint_pref=endpoint_pref,
#                     max_tokens=2500,
#                     temperature=temp,
#                 )
#                 answer = text + f"\n\n_(Endpoint route: {route})_"
#             except Exception as e:
#                 answer = f"Model call failed: {e}"

#             st.session_state.messages.append({"role": "assistant", "content": answer})
#             with st.chat_message("assistant"):
#                 st.markdown(answer)
