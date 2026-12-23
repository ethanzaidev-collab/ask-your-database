"""Streamlit chat UI.  Run with:  streamlit run app.py"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from askdb.agent import Answer, ask
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly
from askdb.llm import OfflineDemoLLM, get_llm

SAMPLE_QUESTIONS = [
    "Show monthly revenue for 2025",
    "Which 5 products generated the most revenue?",
    "How many completed orders came from each country?",
    "Revenue by sales channel",
]

st.set_page_config(page_title="Ask Your Database", page_icon="📊", layout="centered")


@st.cache_resource
def load_resources():
    if not DEFAULT_DB.exists():
        build_sample_db()
    return connect_readonly(DEFAULT_DB), get_llm()


def render(answer: Answer) -> None:
    st.markdown(answer.summary)
    if not answer.answered:
        if answer.error:
            with st.expander("Details"):
                st.code(answer.error)
        return
    if answer.source == "governed":
        st.caption("Governed answer: built from the official metric definitions.")
    else:
        st.caption("Free-form SQL: outside the governed catalog, so review the query below.")
    frame = pd.DataFrame(answer.display_rows, columns=answer.columns)
    if answer.chart:
        x, y = answer.chart["x"], answer.chart["y"]
        plot = frame[[x, y]].copy()
        plot[y] = pd.to_numeric(plot[y], errors="coerce")
        plot = plot.set_index(x)
        if answer.chart["type"] == "line":
            st.line_chart(plot)
        else:
            st.bar_chart(plot)
    st.dataframe(frame, hide_index=True, width="stretch")
    with st.expander("SQL that was run"):
        st.code(answer.sql, language="sql")
        if answer.attempts > 1:
            st.caption(f"Fixed automatically after {answer.attempts - 1} failed attempt(s).")


connection, llm = load_resources()

st.title("Ask Your Database")
st.caption("Plain-English questions, answered from a read-only database. Every answer shows its SQL.")

with st.sidebar:
    st.subheader("Try a question")
    for sample in SAMPLE_QUESTIONS:
        if st.button(sample, width="stretch"):
            st.session_state.pending = sample
    if isinstance(llm, OfflineDemoLLM):
        st.info("Offline demo mode: only the sample questions work. Set an API key to ask anything.")

if "history" not in st.session_state:
    st.session_state.history = []

for past_question, past_answer in st.session_state.history:
    with st.chat_message("user"):
        st.markdown(past_question)
    with st.chat_message("assistant"):
        render(past_answer)

question = st.chat_input("Ask about customers, orders, products or revenue") or st.session_state.pop(
    "pending", None
)

if question:
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Working on it..."):
            # One cursor per request keeps the shared connection thread-safe.
            result = ask(question, connection.cursor(), llm)
        render(result)
    st.session_state.history.append((question, result))
