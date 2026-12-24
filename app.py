"""Streamlit chat UI.  Run with:  streamlit run app.py"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import streamlit as st

from askdb.access import load_policy
from askdb.agent import MAX_HISTORY_TURNS, Answer, ask, turn_from
from askdb.audit import open_audit
from askdb.chatgpt_plan import USAGE_URL, ChatGPTPlanLLM
from askdb.database import open_database
from askdb.display import plain
from askdb.limits import limiter_from_env
from askdb.llm import OfflineDemoLLM, get_llm
from askdb.semantic import DEFAULT_MODEL, load_model

SAMPLE_QUESTIONS = [
    "Show monthly revenue for 2025",
    "Which 5 products generated the most revenue?",
    "How many completed orders came from each country?",
    "Revenue by sales channel",
    "What is the repeat customer rate for 2025?",
]

st.set_page_config(page_title="Ask Your Database", page_icon="📊", layout="centered")


def rules_stamp() -> tuple:
    """Changes whenever the semantic model, the access policy or a file beside them is edited.

    The rules are cached under this value, so taking a column or a role away from someone takes
    effect on their next question, not at the next restart.
    """
    folder = Path(os.environ.get("SEMANTIC_MODEL") or DEFAULT_MODEL).resolve().parent
    files = [f for f in folder.iterdir() if f.is_file()] if folder.is_dir() else []
    if os.environ.get("ACCESS_POLICY"):
        files.append(Path(os.environ["ACCESS_POLICY"]))
    return tuple(sorted((str(f), f.stat().st_mtime_ns) for f in files if f.exists()))


@st.cache_resource
def load_services():
    return open_database(), get_llm(), open_audit(), limiter_from_env()


@st.cache_resource(max_entries=2)
def load_rules(stamp: tuple):
    model = load_model()
    return model, load_policy(model=model)


@st.cache_resource(max_entries=64)
def grant_for(user: str, stamp: tuple):
    database = load_services()[0]
    model, policy = load_rules(stamp)
    return policy.grant(user, model, database)


def stop_with(problem: Exception) -> None:
    """A wrong policy or an unreachable database must stop the app, not leave it running without rules."""
    st.error("Ask Your Database is not set up correctly, so it is not answering questions.")
    st.code(f"{type(problem).__name__}: {problem}")
    st.stop()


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
        st.markdown(plain(answer.clarification))
        if live:  # Only the latest question can still be answered with a click.
            for number, option in enumerate(answer.options):
                if st.button(plain(option), key=f"option-{index}-{number}"):
                    st.session_state.pending = option
                    st.rerun()
        return
    st.markdown(plain(answer.summary))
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
        st.code(answer.executed_sql or answer.sql, language="sql", wrap_lines=True)  # one long line is unreadable
        if answer.executed_sql:
            st.caption(f"The access rules for `{answer.user}` were added to this query before it ran.")
        if answer.attempts > 1:
            st.caption(f"Fixed automatically after {answer.attempts - 1} failed attempt(s).")


stamp = rules_stamp()
try:
    database, llm, audit, limiter = load_services()
    model, policy = load_rules(stamp)
except Exception as problem:  # noqa: BLE001 - whatever went wrong at start-up, the answer is the same page
    stop_with(problem)
st.session_state.setdefault("history", [])
history: list[tuple[str, Answer]] = st.session_state.history
grant = None

st.title("Ask Your Database")
st.caption("Plain-English questions, answered from a read-only database. Every answer shows its SQL.")

with st.sidebar:
    if policy:
        users = policy.user_ids()
        start = users.index(policy.default_user) if policy.default_user in users else 0
        user = st.selectbox("Signed in as", users, index=start, help="Demo switcher. A real deployment takes the user from its sign-in system.")
        if st.session_state.get("user") != user:
            # Another user's answers must never carry over into this user's conversation.
            st.session_state.user = user
            history.clear()
        try:
            grant = grant_for(user, stamp)
        except Exception as problem:  # noqa: BLE001 - no grant, no answers
            stop_with(problem)
        st.caption(f"Role: {grant.role}. {grant.description}")
        for note in grant.notes:
            st.caption(f"• {note}")
    st.subheader("Try a question")
    for sample in SAMPLE_QUESTIONS:
        if st.button(sample, width="stretch"):
            st.session_state.pending = sample
    if st.button("New conversation", width="stretch"):
        history.clear()
    st.caption(f"Database: {database.label}")
    st.caption("Follow-ups work: ask a question, then try \"and for 2024?\" or \"only the Web channel\".")
    if isinstance(llm, OfflineDemoLLM):
        st.info(
            "Offline demo mode: only the sample questions work. To ask anything, set an API key, "
            "or use your ChatGPT plan: run `python -m askdb.chatgpt_plan login` and restart."
        )
    elif isinstance(llm, ChatGPTPlanLLM):
        st.caption(f"Using ChatGPT plan · [Manage usage]({USAGE_URL})")

if grant is not None and grant.audit_log and st.sidebar.checkbox("Show audit log"):
    check = audit.verify()
    status = f"{check['entries']} entries, chain intact" if check["ok"] else f"chain broken: {check['problem']}"
    st.subheader("Audit log")
    st.caption(f"Latest entries ({status}). Result rows are never stored.")
    if check["ok"]:
        st.caption("Checkpoint, to keep outside this system; a later check against it shows a shortened or rewritten log:")
        st.code(check["checkpoint"], language=None)
    fields = ("at", "user", "role", "outcome", "row_count", "question")
    st.dataframe(
        pd.DataFrame([{key: entry.get(key) for key in fields} for entry in reversed(audit.read(15))], columns=fields),
        hide_index=True,
        width="stretch",
    )

for position, (past_question, past_answer) in enumerate(history):
    with st.chat_message("user"):
        st.markdown(plain(past_question))  # may be a model-written option the user clicked
    with st.chat_message("assistant"):
        render(past_answer, position, live=position == len(history) - 1)

question = st.chat_input("Ask about customers, orders, products or revenue") or st.session_state.pop(
    "pending", None
)

if question:
    with st.chat_message("user"):
        st.markdown(plain(question))
    with st.chat_message("assistant"), st.spinner("Working on it..."):
        earlier = [turn_from(answer) for _, answer in history][-MAX_HISTORY_TURNS:]
        result = ask(question, database.session(), llm, model=model, history=earlier, grant=grant, audit=audit, limiter=limiter)
    history.append((question, result))
    st.rerun()
