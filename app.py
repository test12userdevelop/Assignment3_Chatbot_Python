# DCNC Assignment 3 – Option 2
# Course Enrolment Chatbot (Streamlit UI + local rule-based engine + optional Bedrock)
# Student ID: s4188813
# Original work tailored to the assignment rubric.

import os
import json
import time
import re
from typing import Dict, Any, List, Tuple

import streamlit as st
import pandas as pd

# Optional Bedrock imports (safe to leave unused)
import boto3
from PyPDF2 import PdfReader

# --------------------------------------------------
# Configuration
# --------------------------------------------------
APP_TITLE = "Course Enrolment Chatbot – s4188813"

# Keep Bedrock off unless you really have credentials
BEDROCK_ON = True
COGNITO_REGION = "ap-southeast-2"
BEDROCK_REGION = "ap-southeast-2"
MODEL_ID = "anthropic.claude-3-haiku-20240307-v1:0"

IDENTITY_POOL_ID = os.getenv("IDENTITY_POOL_ID", "")
USER_POOL_ID     = os.getenv("USER_POOL_ID", "")
APP_CLIENT_ID    = os.getenv("APP_CLIENT_ID", "")
USERNAME         = os.getenv("BEDROCK_USERNAME", "")
PASSWORD         = os.getenv("BEDROCK_PASSWORD", "")

LOG_PATH = "chat_log.csv"   # evaluation log (CSV)
CRC_POLY = 0x07             # CRC-8 polynomial (x^8 + x^2 + x + 1)

# Local JSON files (same folder as app.py)
LOCAL_COURSES_PATH = "courses_data.json"
LOCAL_PROGRAM_PATH = "cyber_security_program_structure.json"

# --------------------------------------------------
# Integrity: CRC-8
# --------------------------------------------------
def crc8(data: bytes, poly: int = CRC_POLY, init: int = 0x00) -> int:
    crc = init
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ poly) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc

# --------------------------------------------------
# Data loading
# --------------------------------------------------
def _normalize_courses(obj) -> Dict[str, Dict[str, Any]]:
    """Ensure dict keyed by COURSECODE -> details."""
    if isinstance(obj, list):
        out: Dict[str, Dict[str, Any]] = {}
        for item in obj:
            code = (item.get("course_code") or "NA").upper()
            out[code] = item
        return out
    return {k.upper(): v for k, v in obj.items()}

@st.cache_data(show_spinner=False)
def load_courses_from_json(file_like) -> Dict[str, Dict[str, Any]]:
    return _normalize_courses(json.load(file_like))

@st.cache_data(show_spinner=False)
def load_program_structure(file_like) -> Dict[str, Any]:
    return json.load(file_like)

def try_load_local_files() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any] | None]:
    courses, structure = {}, None
    if os.path.exists(LOCAL_COURSES_PATH):
        with open(LOCAL_COURSES_PATH, "r", encoding="utf-8") as f:
            courses = _normalize_courses(json.load(f))
    if os.path.exists(LOCAL_PROGRAM_PATH):
        with open(LOCAL_PROGRAM_PATH, "r", encoding="utf-8") as f:
            structure = json.load(f)
    return courses, structure

def extract_text_from_pdfs(files) -> str:
    texts: List[str] = []
    for f in files:
        try:
            r = PdfReader(f)
            for p in r.pages:
                t = p.extract_text() or ""
                if t.strip():
                    texts.append(t.strip())
        except Exception as e:
            texts.append(f"[Failed to read {getattr(f,'name','pdf')}: {e}]")
    return "\n\n".join(texts)

# --------------------------------------------------
# Local rule-based engine
# --------------------------------------------------
HELP_TEXT = (
    "I can help with: enrol, drop, credit transfer, and course info by code "
    "(e.g., COSC1111). Try asking:\n"
    "• How do I enrol?\n"
    "• Can I drop a course?\n"
    "• What is credit transfer?\n"
    "• Tell me about COSC1111"
)

def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())

def _year_key_from_query(q: str) -> str | None:
    """
    Map a query like 'year 2 courses' -> 'year_2_courses' if present.
    If no specific digit, return None so we can show a compact summary.
    """
    digits = re.findall(r"\b([1-8])\b", q)  # support 1..8 just in case
    if digits:
        return f"year_{digits[0]}_courses"
    return None

def course_lookup(query: str, courses: Dict[str, Dict[str, Any]]) -> str:
    # Exact course code
    m = re.search(r"\b([A-Z]{4}\d{4})\b", query.upper())
    if m:
        code = m.group(1)
        if code in courses:
            c = courses[code]
            title = c.get("title", "")
            cp = c.get("credits") or c.get("credit_points") or "12"
            desc = c.get("description", "")
            return f"{code} – {title} ({cp}cp)\n{desc}"

    # Fuzzy by title words
    q = normalize(query)
    best, best_score = None, 0
    for code, c in courses.items():
        title = (c.get("title") or "").lower()
        score = sum(w in title for w in q.split())
        if score > best_score:
            best_score, best = score, (code, c)
    if best and best_score > 0:
        code, c = best
        return f"{code} – {c.get('title','')}"
    return ""

def local_answer(user_q: str,
                 courses: Dict[str, Dict[str, Any]],
                 structure: Dict[str, Any] | None) -> str:
    q = normalize(user_q)
    if not q:
        return "Please type a question. " + HELP_TEXT

    # Intents
    if "help" in q:
        return HELP_TEXT
    if "enrol" in q or "enroll" in q:
        return ("Use Enrolment Online → My Enrolment → Add classes. "
                "Check prerequisites in the handbook before enrolling.")
    if "drop" in q:
        return ("You can drop a course via Enrolment Online before the census date. "
                "After census date, financial/academic penalties may apply.")
    if "credit" in q:
        return ("Credit transfer requires approval from your Program Coordinator. "
                "Submit an application with evidence in Enrolment Online.")

    # Program structure (Year N or compact summary)
    if "year" in q and structure:
        key = _year_key_from_query(q)
        reco = (structure or {}).get("recommended_courses", {})
        if key and key in reco:
            return f"{key.replace('_',' ').title()}: " + ", ".join(reco[key][:12])
        if reco:  # no specific digit → summary
            lines = [f"{k.replace('_',' ').title()}: {', '.join(v[:6])}" for k, v in reco.items()]
            return "\n".join(lines)

    # Course info from courses_data.json
    hit = course_lookup(q, courses)
    if hit:
        return hit

    return "Sorry, I don't have that. " + HELP_TEXT

# --------------------------------------------------
# (Optional) Bedrock helpers — disabled by default
# --------------------------------------------------
def bedrock_credentials():
    idp = boto3.client("cognito-idp", region_name=COGNITO_REGION)
    auth = idp.initiate_auth(
        AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": USERNAME, "PASSWORD": PASSWORD},
        ClientId=APP_CLIENT_ID,
    )
    id_token = auth["AuthenticationResult"]["IdToken"]

    identity = boto3.client("cognito-identity", region_name=COGNITO_REGION)
    identity_id = identity.get_id(
        IdentityPoolId=IDENTITY_POOL_ID,
        Logins={f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{USER_POOL_ID}": id_token},
    )["IdentityId"]

    creds = identity.get_credentials_for_identity(
        IdentityId=identity_id,
        Logins={f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{USER_POOL_ID}": id_token},
    )["Credentials"]
    return creds

def ask_bedrock(context: str, question: str) -> str:
    creds = bedrock_credentials()
    brt = boto3.client(
        "bedrock-runtime",
        region_name=BEDROCK_REGION,
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretKey"],
        aws_session_token=creds["SessionToken"],
    )
    prompt = ("You are an enrolment assistant. Use the context to answer briefly.\n\n"
              f"Context:\n{context}\n\nQuestion: {question}\nAnswer:")
    payload = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 400,
        "temperature": 0.2,
        "top_p": 0.9,
        "messages": [{"role": "user", "content": prompt}]
    }
    resp = brt.invoke_model(
        body=json.dumps(payload),
        modelId=MODEL_ID,
        contentType="application/json",
        accept="application/json"
    )
    result = json.loads(resp["body"].read())
    return result["content"][0]["text"]

# --------------------------------------------------
# Streamlit UI
# --------------------------------------------------
st.set_page_config(page_title=APP_TITLE, layout="centered")
st.title(APP_TITLE)
st.markdown(
    "This chatbot answers enrolment and course questions from **JSON** or **PDF** data. "
    "It also shows **Latency (ms)** and a **CRC-8** checksum for integrity."
)

# Sidebar: quick test questions to populate the log fast
st.sidebar.header("Quick test questions")
QUICK_QUESTIONS = [
    "How do I enrol?",
    "Can I drop a course after census date?",
    "What is credit transfer?",
    "COSC1111",
    "Show me Year 2 courses",
    "List all core subjects in Year 1",
    "Who teaches COSC1111?",
    "Help",
    "asdfgh enrolment?",
    "Can I enrol and drop courses in the same semester?"
]
q_pick = st.sidebar.selectbox("Pick one:", QUICK_QUESTIONS, index=0)
if st.sidebar.button("Send quick question"):
    st.session_state["prefill"] = q_pick

# Try auto-loading local JSON first
courses_obj, structure_obj = try_load_local_files()
auto_loaded = bool(courses_obj) or bool(structure_obj)

# Data source controls (uploads override local files)
mode = st.radio("Choose data source", ["Structured JSON", "Unstructured PDF"])
st.info(f"Student ID: **s4188813**  •  Auto-loaded local JSON: **{auto_loaded}**", icon="✅")

pdf_context = ""
col1, col2 = st.columns(2)
if mode == "Structured JSON":
    with col1:
        file_courses = st.file_uploader("Upload courses_data.json (optional)", type=["json"])
    with col2:
        file_structure = st.file_uploader("Upload cyber_security_program_structure.json (optional)", type=["json"])
    if file_courses:
        courses_obj = load_courses_from_json(file_courses)
    if file_structure:
        structure_obj = load_program_structure(file_structure)
else:
    files_pdf = st.file_uploader("Upload 1..n PDFs", type=["pdf"], accept_multiple_files=True)
    if files_pdf:
        pdf_context = extract_text_from_pdfs(files_pdf)

# Status (good for screenshots)
count_courses = len(courses_obj) if courses_obj else 0
years = list((structure_obj or {}).get("recommended_courses", {}).keys()) if structure_obj else []
st.caption(f"Loaded courses: **{count_courses}** | Program years: **{', '.join(years) if years else '—'}** | PDF chars: **{len(pdf_context)}**")

# Query input
prefill = st.session_state.get("prefill", "")
user_q = st.text_input("Ask a question", value=prefill, placeholder="e.g., How do I enrol? or COSC1111")
run_local = st.checkbox("Use local rule-based engine", value=True)
run_bedrock = st.checkbox("Also ask Bedrock (needs credentials)", value=False)

if run_bedrock and not BEDROCK_ON:
    st.warning("Bedrock is disabled in the code (BEDROCK_ON = False). Leave this unticked for the demo.", icon="⚠️")

# Buttons row (Clear log is helpful for a clean screenshot)
cbtn1, cbtn2 = st.columns(2)
go = cbtn1.button("Get Answer")
clear = cbtn2.button("Clear evaluation log")

if clear and os.path.exists(LOG_PATH):
    os.remove(LOG_PATH)
    st.success("Log cleared.")

if go:
    if not user_q.strip():
        st.warning("Please enter a question.")
    else:
        results = []

        # --- Local engine ---
        if run_local:
            t0 = time.time()
            reply_local = local_answer(user_q, courses_obj, structure_obj)
            latency_local = round((time.time() - t0) * 1000, 1)
            crc_local = crc8(reply_local.encode())
            results.append(("Local", reply_local, latency_local, crc_local))

        # --- Bedrock (optional) ---
        if run_bedrock and BEDROCK_ON and USERNAME and PASSWORD and IDENTITY_POOL_ID and USER_POOL_ID and APP_CLIENT_ID:
            context = ""
            if courses_obj:
                brief = [f"{code}: {c.get('title','')}" for code, c in list(courses_obj.items())[:40]]
                context += "Courses:\n" + "\n".join(brief) + "\n"
            if structure_obj:
                context += "\nStructure:\n" + json.dumps(structure_obj.get("recommended_courses", {})) + "\n"
            if pdf_context:
                context += "\nPDF Extract:\n" + pdf_context[:2000]
            t0 = time.time()
            try:
                reply_bedrock = ask_bedrock(context, user_q)
            except Exception as e:
                reply_bedrock = f"[Bedrock error: {e}]"
            latency_bedrock = round((time.time() - t0) * 1000, 1)
            crc_bedrock = crc8(reply_bedrock.encode())
            results.append(("Bedrock", reply_bedrock, latency_bedrock, crc_bedrock))

        # Display results (screenshot-friendly)
        for engine, reply, latency, crc in results:
            st.subheader(f"{engine} answer")
            st.write(reply)
            c1, c2 = st.columns(2)
            c1.metric("Latency (ms)", f"{latency}")
            c2.metric("CRC-8", f"0x{crc:02X}")

        # Log for evaluation table
        if results:
            rows = []
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            for engine, reply, latency, crc in results:
                rows.append({
                    "timestamp": ts,
                    "engine": engine,
                    "question": user_q,
                    "answer": reply,
                    "latency_ms": latency,
                    "crc8_hex": f"{crc:02X}"
                })
            df = pd.DataFrame(rows)
            if os.path.exists(LOG_PATH):
                df.to_csv(LOG_PATH, mode="a", header=False, index=False)
            else:
                df.to_csv(LOG_PATH, index=False)
            st.success(f"Logged to {LOG_PATH}. Use it to build the evaluation table.")

            # Show last results & download
            with st.expander("Show evaluation log (last 10)"):
                try:
                    df_all = pd.read_csv(LOG_PATH)
                    st.dataframe(df_all.tail(10), use_container_width=True)
                    st.download_button(
                        "Download full log (CSV)",
                        df_all.to_csv(index=False).encode("utf-8"),
                        file_name="chat_log.csv",
                        mime="text/csv"
                    )
                except Exception as e:
                    st.caption(f"No log yet or cannot read file: {e}")

# Footer
st.markdown(
    "<hr/><small>This app uses a local rule-based engine and an optional Bedrock call. "
    "For the assignment demo you can keep it local only; Bedrock is disabled by default.</small>",
    unsafe_allow_html=True
)
