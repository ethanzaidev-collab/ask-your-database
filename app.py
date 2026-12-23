"""Streamlit chat UI.  Run with:  streamlit run app.py"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from askdb.agent import MAX_HISTORY_TURNS, Answer, ask, turn_from
from askdb.database import open_database
from askdb.llm import OfflineDemoLLM, get_llm

SAMPLE_QUESTIONS = [
    "Show monthly revenue for 2025",
    "Which 5 products generated the most revenue?",
    "How many completed orders came from each country?",
    "Revenue by sales channel",
    "What is the repeat customer rate for 2025?",
]

st.set_page_config(page_title="Ask Your Database", page_icon="📊", layout="centered")


@st.cache_resource
def load_resources():
    return open_database(), get_llm()


def styled(frame: pd.DataFrame):
    """Readable numbers: thousands separators, two decimals for amounts, plain years."""
    formats = {}
    for column in frame.columns:
        series = frame[column]
        if pd.api.types.is_float_dtype(series):
            small = bool(len(series)) and series.abs().max() < 1
            formats[column] = "{:,.4g}" if small else "{:,.2f}"
        elif pd.api.types.is_integer_dtype(series) and len(series) and series.abs().max() >= 10_000:
            formats[column] = "{:,}"  # counts get separators; years and small numbers stay plain
    return frame.style.format(formats, na_rep="")


def render(answer: Answer, index: int, live: bool) -> None:
    if answer.clarification:
        st.markdown(answer.clarification)
        if live:  # Only the latest question can still be answered with a click.
            for number, option in enumerate(answer.options):
                if st.button(option, key=f"option-{index}-{number}"):
                    st.session_state.pending = option
                    st.rerun()
        return
    st.markdown(answer.summary)
    if not answer.answered:
        if answer.error:
            with st.expander("Details"):
                st.code(answer.error)
        return
    if answer.source == "verified":
        st.caption(f"Verified answer: this query was {answer.provenance} and ran unchanged.")
    elif answer.source == "governed":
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
    st.dataframe(styled(frame), hide_index=True, width="stretch")
    with st.expander("SQL that was run"):
        st.code(answer.sql, language="sql")
        if answer.attempts > 1:
            st.caption(f"Fixed automatically after {answer.attempts - 1} failed attempt(s).")


database, llm = load_resources()
st.session_state.setdefault("history", [])
history: list[tuple[str, Answer]] = st.session_state.history

st.title("Ask Your Database")
st.caption("Plain-English questions, answered from a read-only database. Every answer shows its SQL.")

with st.sidebar:
    st.subheader("Try a question")
    for sample in SAMPLE_QUESTIONS:
        if st.button(sample, width="stretch"):
            st.session_state.pending = sample
    if st.button("New conversation", width="stretch"):
        history.clear()
    st.caption(f"Database: {database.label}")
    st.caption("Follow-ups work: ask a question, then try \"and for 2024?\" or \"only the Web channel\".")
    if isinstance(llm, OfflineDemoLLM):
        st.info("Offline demo mode: only the sample questions work. Set an API key to ask anything.")

for position, (past_question, past_answer) in enumerate(history):
    with st.chat_message("user"):
        st.markdown(past_question)
    with st.chat_message("assistant"):
        render(past_answer, position, live=position == len(history) - 1)

question = st.chat_input("Ask about customers, orders, products or revenue") or st.session_state.pop(
    "pending", None
)

if question:
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"), st.spinner("Working on it..."):
        earlier = [turn_from(answer) for _, answer in history][-MAX_HISTORY_TURNS:]
        result = ask(question, database.session(), llm, history=earlier)
    history.append((question, result))
    st.rerun()
