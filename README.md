# FinRAG — Excel → Facts → Chat

```bash
streamlit run src/finrag/ui/streamlit_app.py
```

A compact, **enterprise-grade** pipeline that turns messy Excel databooks into **auditable financial facts** you can chat with. The system normalizes the data, keeps **data lineage** (workbook/sheet/row/col), and computes all metrics in **full precision**. Display rounding—when shown—is cosmetic only.

---

## TL;DR

- **Upload** one or more `.xlsx`.
- The parser finds irregular tables; the extractor pulls **candidates** for:
  - Revenue, Gross Profit, EBITDA (reported/adjusted), QoE “Total adjustments”, Working Capital.
- The app **auto-selects** the best candidate for each metric (deterministic first/best match) and builds **normalized series** (the **source of truth**).
- It computes **GM%**, **Revenue YoY**, **WC deltas & YoY**, and prepares an auditable payload with **provenance** (workbook/sheet/row/col).
- You **chat** with those numbers. Answers prefer the normalized series and show formulas.
- **(Optional)** Neo4j integration stores series and flags QoE formula mismatches.

> There is **no pinning UI**. Selection is automatic and deterministic to keep the flow simple.

---

## Why this structure

- **Deterministic core, probabilistic edge.** Parsing & metrics are pure Python; the LLM only verbalizes what’s already computed.
- **Provenance-first.** Every number is traceable back to workbook/sheet/row/col the app auto-selected.
- **Extensible.** Add patterns/metrics via `patterns.yml` without touching the UI.

---

## Installation

```bash
# 1) Create a venv
python3 -m venv venv
source venv/bin/activate

# 2) Install deps
pip install -U pip
pip install -r requirements.txt
```

### Environment

Create a `.env` in the project root - .env.example for what to add

> If Neo4j isn’t available, the graph layer is skipped automatically.

---

## Run

```bash
streamlit run src/finrag/ui/streamlit_app.py
```

You’ll see:

1. **Provider & Model** picker (Groq/OpenAI)  
2. **Upload** your `.xlsx`  
3. **Parsed Tables Summary**  
4. **Auto-Computed Metrics (Fact Box)** — candidate series discovered via regex patterns  
5. **Finals** — **auto-selected normalized series** (source of truth) + derived metrics  
6. **Chat** — ask questions; answers prefer normalized series, include formulas, and carry provenance  



## How it works (end-to-end)

### 1) Parsing — `parsing/workbook_parser.py`
- Treat each sheet as a grid; normalize cells.
- Find dense blocks via connected components (+ light morphological close).
- Recursively split by empty rows/cols to separate adjacent tables.
- Promote header rows when appropriate and trim empty borders.
- Write each table to CSV (temp dir) and return a **summary DataFrame** with workbook/sheet/table_index/shape/density/csv_path.

### 2) Pattern registry — `extraction/registry.py`
- Load **`patterns.yml`** (from the repo root).
- Compile label regexes (case-insensitive) for:
  - revenue, gross profit, ebitda_reported, ebitda_adjusted, qoe_total, working_capital.

### 3) Candidates → FactBox — `extraction/metrics.py`
- For each label, scan tables for matching cells and read the **contiguous run of numbers to the right** as a candidate series.
- Attempt to infer year labels from header bands; sort chronologically when possible.
- Build a **FactBox**:
  - primary snapshots,
  - **all candidates** (for transparency),
  - derived metrics: GM%, Revenue YoY, WC YoY/deltas, and Adjusted EBITDA if only Reported+QoE exist.

### 4) Auto-selection (no UI) — `ui/streamlit_app.py`
- Deterministically **auto-selects the first/best candidate** per metric to form **normalized series** (source of truth).
- Preserve **provenance** for each selected metric: workbook/sheet/row/col.

### 5) Finals assembly — `extraction/metrics.py::build_finals_from_pins`
- Re-extract directly from the **auto-selected coordinates** (not from derived tables).
- Compute GM%, Revenue YoY, WC deltas/YoY.
- Return a `Finals` object with **full-precision floats** and **Provenance** (safe to JSON via `to_dict()`).

### 6) (Optional) GraphRAG — `graph/neo4j_rag.py`
- Store metrics as `(Metric)–(Period)–(Number)` scoped by dataset key.
- Register a simple rule: **Adjusted = Reported + QoE**.
- Run a Cypher check, and flag periods with mismatches (attach `(:Flag {kind:'qoe_mismatch'})`).
- Why it matters:
  - **Validation at query-time**: catch sign flips/missing lines before they become narrative.
  - **Lineage at scale**: stitch many workbooks, trace sources, and audit changes over time.

### 7) LLM routing — `llm/router.py`
- `list_models_safe`, `model_exists` support the model picker.
- `call_llm_safely` chooses **Responses** vs **Chat** and retries with multiple input encodings.
- Temperature policy: GPT-5 → 1.0; others → 0.2 (analyst mode).

### 8) UI — `ui/streamlit_app.py`
- Handles uploads, temp dirs, model selection, and chat.
- Builds a strict context for the LLM:
  - **Normalized series (source of truth)** → **(derived) FactBox** → **(optional) Neo4j validation notes**.
- The model is instructed to **prefer normalized series**, **show formulas**, and **surface discrepancies** rather than smoothing them over.

---

## `patterns.yml` (repo root)

Adjust labels per client without code changes.



## Security & privacy

- Files are processed locally in a temporary directory.
- Only the **structured numbers** you choose are sent to your LLM provider.
- Disable external LLMs or point to a private endpoint if stricter controls are required.
- Neo4j writes are **scoped by dataset key** to avoid cross-contamination.




## Accuracy • Generalizability • Practicality

- **Accuracy**
  - Numbers are read directly from **cell coordinates** (auto-selected).
  - Calculations are deterministic; validation rules can be enforced in Neo4j.

- **Generalizability**
  - Regex-driven label discovery via `patterns.yml`.
  - Robust to multi-table sheets, sparse headers, and gaps.

- **Practicality**
  - One-file upload → normalized facts → chat.
  - Deterministic defaults require no manual tuning.
  - Lean code; easy to extend and unit-test.

