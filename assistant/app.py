"""Streamlit chat UI.   streamlit run assistant/app.py"""
import json
import os
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anthropic  # noqa: E402

from agent import BUDGET_USD, BudgetExceeded, ask, spent_so_far  # noqa: E402
from engine import get_engine  # noqa: E402

st.set_page_config(page_title="Baby safety, by the numbers", page_icon="🍼", layout="centered")

EXAMPLES = [
    "My son pinched his fingers in his folding high chair last night. Has that happened to other little ones?",
    "How do babies get hurt in cradles, and how does it change as they get older?",
    "What are the most common problems with baby swings?",
    "Are injuries from infant walkers going up?",
    "Which products send kids to the ER with the most serious injuries?",
    "What should I watch out for when my baby starts crawling?",
    "Should I buy a used car seat?",
]


@st.cache_resource(show_spinner="Loading 198,000 ER cases and the narrative index…")
def engine():
    return get_engine()


def client():
    key = os.environ.get("ANTHROPIC_API_KEY") or st.session_state.get("api_key")
    try:
        key = key or st.secrets.get("ANTHROPIC_API_KEY")
    except Exception:
        pass
    return anthropic.Anthropic(api_key=key) if key else None


e = engine()
st.session_state.setdefault("turns", [])
st.session_state.setdefault("spent", 0.0)

with st.sidebar:
    st.subheader("Try asking")
    for q in EXAMPLES:
        if st.button(q, use_container_width=True):
            st.session_state["pending"] = q
    st.divider()
    if not client():
        st.session_state["api_key"] = st.text_input("Anthropic API key", type="password")
    st.caption(f"Session cost so far: ${st.session_state['spent']:.4f} · "
               f"all runs: ${spent_so_far():.4f} of ${BUDGET_USD:.2f} cap")
    st.caption(f"Index: {e.model_name} ({e.backend}) · {len(e.cases):,} ER cases, 2020–2025")
    st.caption("Data: CPSC NEISS emergency-room sample, children 0–2. Shows what happened at ER visits, "
               "not how likely an injury is. Not medical advice; in an emergency call 911.")

st.title("🍼 Baby safety, by the numbers")
st.caption("Ask about an incident or a product. Answers come from ~198,000 real U.S. ER visits for kids 0–2.")

for t in st.session_state["turns"]:
    with st.chat_message(t["role"]):
        st.markdown(t["content"])
        if t.get("meta"):
            m = t["meta"]
            v = m["verification"]
            badge = ("✅ every figure traced to the data" if v["grounded"]
                     else f"⚠️ figures not found in tool output: {', '.join(v['unverified'])}")
            if m.get("truncated"):
                badge = "⚠️ answer was cut off by the length limit · " + badge
            st.caption(f"{badge} · {m['seconds']:.1f}s · ${m['cost']:.4f}")
            with st.expander("How this answer was computed"):
                for c in m["calls"]:
                    st.markdown(f"**{c['tool']}** `{json.dumps(c['input'])}`")
                    st.json(c["output"], expanded=False)

q = st.chat_input("e.g. my baby rolled off the changing table") or st.session_state.pop("pending", None)
if q:
    c = client()
    if not c:
        st.error("Add an Anthropic API key in the sidebar (or set ANTHROPIC_API_KEY).")
        st.stop()
    history = [{"role": t["role"], "content": t["content"]} for t in st.session_state["turns"][-6:]]
    st.session_state["turns"].append({"role": "user", "content": q})
    with st.spinner("Looking through ER cases…"):
        try:
            r = ask(q, history=history, client=c)
        except BudgetExceeded as ex:
            st.session_state["turns"].pop()
            st.error(str(ex))
            st.stop()
    st.session_state["spent"] += r.cost_usd
    st.session_state["turns"].append({"role": "assistant", "content": r.answer or "_(no answer)_", "meta": {
        "verification": r.verification, "seconds": r.seconds, "cost": r.cost_usd, "calls": r.tool_calls,
        "truncated": r.truncated}})
    st.rerun()
