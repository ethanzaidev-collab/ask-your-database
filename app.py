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
from askdb.display import INK, MUTED, PROVENANCE, RULE, audit_table, chart_of, figure_of, label_of, plain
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

# Questions are set in the serif, answers in the sans: the type says who is speaking, so no avatars.
# The rule down the left of an answer says where it came from, in the three colours of the theme.
STYLE = f"""<style>
.stMainBlockContainer, [data-testid="stBottomBlockContainer"] {{ max-width: 52rem; }}
.stMainBlockContainer {{ padding-top: 3.25rem; }}
h1 {{ letter-spacing: -0.015em; padding-bottom: 0.2rem !important; }}
[data-testid="stChatMessage"] {{ background: transparent; padding: 0; gap: 0; }}
[data-testid^="stChatMessageAvatar"] {{ display: none; }}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {{
  border-top: 1px solid {RULE}; padding-top: 1.5rem; margin-top: 1.1rem; }}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) p {{
  font-family: "Source Serif", "Source Serif 4", Georgia, serif; font-size: 1.45rem; font-weight: 600; line-height: 1.25; color: {INK}; }}
[class*="st-key-answer-"] {{ border-left: 3px solid {RULE}; padding: 0.15rem 0 0.35rem 1.15rem; }}
[class*="st-key-answer-verified-"] {{ border-left-color: {PROVENANCE["verified"]}; }}
[class*="st-key-answer-governed-"] {{ border-left-color: {PROVENANCE["governed"]}; }}
[class*="st-key-answer-sql-"] {{ border-left-color: {PROVENANCE["sql"]}; }}
[class*="st-key-source-"] [data-testid="stCaptionContainer"] {{ opacity: 1; }}
[class*="st-key-source-"] p {{ font-size: 0.92rem; font-weight: 600; }}
[class*="st-key-source-verified-"] p {{ color: {PROVENANCE["verified"]}; }}
[class*="st-key-source-governed-"] p {{ color: {PROVENANCE["governed"]}; }}
[class*="st-key-source-sql-"] p {{ color: {PROVENANCE["sql"]}; }}
[class*="st-key-cut-"] [data-testid="stCaptionContainer"] {{ opacity: 1; }}
[class*="st-key-cut-"] p {{ font-size: 0.92rem; font-weight: 600; color: {INK}; }}
[class*="st-key-answer-"] [data-testid="stMarkdownContainer"] > p {{ font-size: 1.06rem; line-height: 1.55; }}
[data-testid="stMetric"] {{ padding: 0.5rem 0 0.25rem; }}
[class*="st-key-answer-"] [data-testid="stMetricValue"] p {{ font-size: inherit; line-height: inherit; }}
[class*="st-key-answer-"] [data-testid="stMetricLabel"] p {{ font-size: 0.92rem; line-height: 1.3; }}
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * {{ font-family: "Source Serif", "Source Serif 4", Georgia, serif;
  line-height: 1.15; font-variant-numeric: tabular-nums lining-nums; color: {INK}; }}
[data-testid="stMetricLabel"] p {{ color: {MUTED}; font-size: 0.92rem; }}
.st-key-samples [data-testid="stVerticalBlock"], .st-key-samples {{ gap: 0; }}
.st-key-samples [data-testid="stCaptionContainer"] {{ padding-bottom: 0.9rem; }}
.st-key-samples button {{ justify-content: flex-start; text-align: left; padding: 0.8rem 0; border-radius: 0;
  border-bottom: 1px solid {RULE}; color: {INK}; }}
.st-key-samples button > div, .st-key-samples button span {{ justify-content: flex-start; text-align: left; width: 100%; }}
.st-key-samples [data-testid="stButton"]:first-of-type button {{ border-top: 1px solid {RULE}; }}
.st-key-samples button:hover, .st-key-samples button:focus-visible {{ color: {PROVENANCE["governed"]}; border-bottom-color: {PROVENANCE["governed"]}; }}
.st-key-samples button p {{ font-size: 1.08rem; }}
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{ line-height: 1.5; }}
.audit-log {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; line-height: 1.4; color: {INK}; }}
.audit-log th, .audit-log td {{ text-align: left; vertical-align: top; padding: 0.6rem 1rem 0.6rem 0; border-bottom: 1px solid {RULE}; }}
.audit-log th {{ color: {MUTED}; font-weight: 400; border-bottom-color: {INK}; }}
.audit-log th:last-child, .audit-log td:last-child {{ padding-right: 0; }}
.audit-log .at {{ white-space: nowrap; color: {MUTED}; font-variant-numeric: tabular-nums; }}
.audit-log .who small {{ display: block; color: {MUTED}; font-size: 0.85rem; }}
.audit-log .outcome {{ white-space: nowrap; }}
.audit-log .outcome i {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 0.45rem; background: {RULE}; }}
.audit-log .outcome i.verified {{ background: {PROVENANCE["verified"]}; }}
.audit-log .outcome i.governed {{ background: {PROVENANCE["governed"]}; }}
.audit-log .outcome i.sql {{ background: {PROVENANCE["sql"]}; }}
.audit-log .rows {{ text-align: right; font-variant-numeric: tabular-nums; }}
</style>"""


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


SOURCE_NOTES = {
    "governed": "Governed answer: built from the official metric definitions.",
    "sql": "Free-form SQL: outside the governed catalog, so review the query below.",
}


def render(answer: Answer, index: int, live: bool) -> None:
    source = answer.source if answer.answered and not answer.clarification else "none"
    with st.container(key=f"answer-{source}-{index}"):
        if answer.clarification:
            st.markdown(plain(answer.clarification))
            if live:  # Only the latest question can still be answered with a click.
                for number, option in enumerate(answer.options):
                    if st.button(plain(option), key=f"option-{index}-{number}"):
                        st.session_state.pending = option
                        st.rerun()
            return
        if not answer.answered:
            st.markdown(plain(answer.summary))
            if answer.error:
                with st.expander("Details"):
                    st.code(answer.error)
            return
        with st.container(key=f"source-{source}-{index}"):
            if source == "verified":
                st.caption(f"Verified answer: this query was {answer.provenance} and ran unchanged.")
            else:
                st.caption(SOURCE_NOTES.get(source, SOURCE_NOTES["sql"]))
        st.markdown(plain(answer.summary))
        frame = pd.DataFrame(answer.display_rows, columns=answer.columns)
        if answer.truncated:
            with st.container(key=f"cut-{index}"):
                st.caption(
                    f"Incomplete: these are the first {len(frame):,} rows of a longer result. "
                    "Ask for a total, a shorter period or a top-N to see all of it."
                )
        if len(frame) == 1 and len(frame.columns) <= 4:
            # One row is a handful of figures, not a table.
            for column, cell in zip(frame.columns, st.columns(len(frame.columns)), strict=True):
                cell.metric(label_of(column), figure_of(frame[column].iloc[0], column))
        else:
            if answer.chart and not answer.truncated:  # a chart of the first rows would read as the whole picture
                st.altair_chart(chart_of(frame, answer.chart), theme=None, width="stretch")
            labels = {column: st.column_config.Column(label_of(column)) for column in frame.columns}
            st.dataframe(styled(frame), hide_index=True, width="stretch", column_config=labels)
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

st.html(STYLE)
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
    show_audit = grant is not None and grant.audit_log and st.checkbox("Show audit log")
    if st.button("New conversation", width="stretch"):
        history.clear()
    st.caption(f"Database: {database.label}")
    if isinstance(llm, OfflineDemoLLM):
        st.caption(
            "Offline demo mode: only the sample questions work. To ask anything, set an API key, "
            "or use your ChatGPT plan: run `python -m askdb.chatgpt_plan login` and restart."
        )
    elif isinstance(llm, ChatGPTPlanLLM):
        st.caption(f"Answers use your ChatGPT plan. [Manage usage]({USAGE_URL})")

if show_audit:
    check = audit.verify()
    status = f"{check['entries']} entries, chain intact" if check["ok"] else f"chain broken: {check['problem']}"
    st.subheader("Audit log")
    st.caption(f"Latest entries ({status}). Result rows are never stored.")
    if check["ok"]:
        st.caption("Checkpoint, to keep outside this system; a later check against it shows a shortened or rewritten log:")
        st.code(check["checkpoint"], language=None)
    st.html(audit_table(list(reversed(audit.read(15)))))

if not history and not show_audit and "pending" not in st.session_state:
    # An empty page is an invitation: the questions are one click away, in the place the answer will appear.
    with st.container(key="samples"):
        st.caption("Try one of these, or type your own below. After an answer, follow-ups such as \"and for 2024?\" work.")
        for number, sample in enumerate(SAMPLE_QUESTIONS):
            if st.button(sample, key=f"sample-{number}", type="tertiary", width="stretch"):
                st.session_state.pending = sample
                st.rerun()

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
