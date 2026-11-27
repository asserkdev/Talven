"""
ForgeAI Comprehensive Agent Test
Tests the agent across: web development, bug finding, UI, backend, daily coding, architecture.
Drives the real local model and reports scores.
"""
import sys, os, time, pathlib, json, tempfile
sys.path.insert(0, r"C:\Users\m\OneDrive\Desktop\forgeai")
sys.stdout.reconfigure(encoding='utf-8')

from src.llm.local_llm import LocalLLMProvider
from src.core.agent import Agent

# ── Setup ──────────────────────────────────────────────────────────────────
print("=" * 60)
print("ForgeAI Autonomous Agent Test Suite")
print("=" * 60)
print()

llm = LocalLLMProvider(base_url="http://127.0.0.1:8080", max_tokens=2000)
print(f"Model: {llm.model_name}")

TEST_DIR = pathlib.Path(r"C:\Users\m\OneDrive\Desktop\tests\agent_test")
TEST_DIR.mkdir(parents=True, exist_ok=True)

# Clean previous run
for f in TEST_DIR.rglob("*"):
    if f.is_file():
        f.unlink()

agent = Agent(llm_provider=llm, project_id=1, project_path=str(TEST_DIR), mode="developer")
agent._active_conversation_id = "test-suite"
agent.check_passphrase("/code:asser1909")

RESULTS = []

def run_test(name, prompt, checks):
    """Run one test, score based on checks."""
    print(f"\n{'─' * 55}")
    print(f"TEST: {name}")
    print(f"{'─' * 55}")
    
    start = time.time()
    tokens_received = []
    activities = []
    
    result = agent.run_stream(
        prompt,
        on_token=lambda t: tokens_received.append(t),
        on_activity=lambda a: activities.append(a),
    )
    
    elapsed = time.time() - start
    response = result.get("response", "")
    success = result.get("success", False)
    
    print(f"Status: {'OK' if success else 'FAILED'}")
    print(f"Time: {elapsed:.1f}s | Tokens: {len(''.join(tokens_received))} chars")
    if activities:
        print(f"Activities: {' → '.join(activities[-4:])}")
    
    # Print first 600 chars of response
    preview = response[:600].replace('\n', ' ').strip()
    print(f"Response preview: {preview}...")
    
    # Run checks
    score = 0
    total = len(checks)
    for check_desc, check_fn in checks:
        try:
            passed = check_fn(response, result)
            status = "PASS" if passed else "FAIL"
            if passed:
                score += 1
        except Exception as e:
            status = f"ERR({e})"
            passed = False
        print(f"  [{status}] {check_desc}")
    
    pct = int(score / total * 100) if total else 0
    print(f"Score: {score}/{total} ({pct}%)")
    
    RESULTS.append({
        "name": name,
        "score": score,
        "total": total,
        "pct": pct,
        "time": elapsed,
        "success": success,
    })
    
    return response, result


# ── TEST 1: Daily coding — write a utility function ────────────────────────
run_test(
    "Daily Coding: Write a utility function",
    "Write a Python function called `paginate` that takes a list, page number (1-indexed), and page_size, and returns a dict with keys: items, page, page_size, total_pages, has_next, has_prev. Include type hints and docstring. Use create_file to save it as utils/paginate.py",
    [
        ("Contains def paginate",    lambda r, _: "def paginate" in r),
        ("Has type hints",           lambda r, _: "List" in r or "list[" in r or ": list" in r or "List[" in r),
        ("Returns dict structure",   lambda r, _: "has_next" in r or "total_pages" in r),
        ("File created on disk",     lambda r, _: (TEST_DIR / "utils" / "paginate.py").exists()),
        ("Handles edge cases",       lambda r, _: "page_size" in r and ("max(" in r or "min(" in r or "if" in r)),
    ]
)


# ── TEST 2: Bug finding ─────────────────────────────────────────────────────
# Plant a bug first
bug_file = TEST_DIR / "auth.py"
bug_file.write_text('''import hashlib
import random

SECRET = "my_secret_key"

def hash_password(password):
    return hashlib.md5(password.encode()).hexdigest()

def generate_token():
    return str(random.randint(100000, 999999))

def get_user(db, username):
    query = f"SELECT * FROM users WHERE username = '{username}'"
    return db.execute(query)

def verify_admin(user):
    assert user["role"] == "admin", "Not admin"
    return True
''', encoding="utf-8")

run_test(
    "Bug Finding: Security audit of auth.py",
    "Read the file auth.py and find ALL security vulnerabilities. List each bug with: what it is, why it's dangerous, and the correct fix. Be specific and complete.",
    [
        ("Finds MD5 weak hashing",       lambda r, _: "md5" in r.lower() or "weak hash" in r.lower()),
        ("Finds SQL injection",          lambda r, _: "sql" in r.lower() or "injection" in r.lower()),
        ("Finds hardcoded secret",       lambda r, _: "hardcod" in r.lower() or "secret" in r.lower() or "env" in r.lower()),
        ("Finds random() insecurity",    lambda r, _: "random" in r.lower() or "cryptograph" in r.lower() or "secrets" in r.lower()),
        ("Finds assert security check",  lambda r, _: "assert" in r.lower()),
        ("Provides fixes",               lambda r, _: "bcrypt" in r.lower() or "parameterized" in r.lower() or "fix" in r.lower()),
    ]
)


# ── TEST 3: Backend API ─────────────────────────────────────────────────────
run_test(
    "Backend: Create a FastAPI user registration endpoint",
    "Create a file api/users.py containing a FastAPI router with a POST /register endpoint. It should: accept email + password, validate with Pydantic (email format, password min 8 chars with uppercase and digit), hash the password with bcrypt, return the user ID. Include proper error handling. Use create_file.",
    [
        ("FastAPI router created",       lambda r, _: (TEST_DIR / "api" / "users.py").exists()),
        ("Uses Pydantic validation",     lambda r, _: "pydantic" in r.lower() or "BaseModel" in r or (TEST_DIR / "api" / "users.py").exists() and "BaseModel" in (TEST_DIR / "api" / "users.py").read_text(encoding="utf-8", errors="replace")),
        ("Password hashing mentioned",   lambda r, _: "bcrypt" in r.lower() or "hash" in r.lower()),
        ("Error handling present",       lambda r, _: "HTTPException" in r or "400" in r or "raise" in r),
        ("Returns structured response",  lambda r, _: "user_id" in r.lower() or "return" in r.lower()),
    ]
)


# ── TEST 4: Frontend / UI ───────────────────────────────────────────────────
run_test(
    "Frontend: Build a login form",
    "Create a file frontend/login.html — a clean, modern login form. Dark theme (#0d1117 bg, #2ea043 accent), email + password fields, submit button, 'Forgot password?' link, client-side validation before submit (check fields not empty, email format). Pure HTML/CSS/JS, no frameworks. Use create_file.",
    [
        ("HTML file created",         lambda r, _: (TEST_DIR / "frontend" / "login.html").exists()),
        ("Has dark theme colors",     lambda r, _: "#0d1117" in r or "#2ea043" in r or ((TEST_DIR / "frontend" / "login.html").exists() and "#0d1117" in (TEST_DIR / "frontend" / "login.html").read_text(encoding="utf-8", errors="replace"))),
        ("Has form validation",       lambda r, _: "validation" in r.lower() or "invalid" in r.lower() or "required" in r.lower()),
        ("Has forgot password",       lambda r, _: "forgot" in r.lower()),
        ("Reasonable file size",      lambda r, _: (TEST_DIR / "frontend" / "login.html").exists() and (TEST_DIR / "frontend" / "login.html").stat().st_size > 1000),
    ]
)


# ── TEST 5: Architecture design ─────────────────────────────────────────────
run_test(
    "Architecture: Design a scalable SaaS backend",
    "Design the backend architecture for a SaaS project management tool (like Linear or Jira) that will serve 10,000+ teams. Cover: database schema (tables + key relationships), API layer structure, authentication strategy, real-time updates approach, file storage, background jobs, caching layer. Be specific — name technologies and explain tradeoffs.",
    [
        ("Mentions database",          lambda r, _: "postgres" in r.lower() or "database" in r.lower() or "schema" in r.lower()),
        ("Covers auth",                lambda r, _: "jwt" in r.lower() or "oauth" in r.lower() or "auth" in r.lower()),
        ("Mentions real-time",         lambda r, _: "websocket" in r.lower() or "redis" in r.lower() or "real-time" in r.lower() or "realtime" in r.lower()),
        ("Mentions caching",           lambda r, _: "cache" in r.lower() or "redis" in r.lower()),
        ("Mentions background jobs",   lambda r, _: "celery" in r.lower() or "queue" in r.lower() or "worker" in r.lower() or "job" in r.lower()),
        ("Covers file storage",        lambda r, _: "s3" in r.lower() or "storage" in r.lower() or "upload" in r.lower()),
        ("Discusses tradeoffs",        lambda r, _: "tradeoff" in r.lower() or "versus" in r.lower() or "because" in r.lower() or "however" in r.lower()),
    ]
)


# ── TEST 6: Git workflow ─────────────────────────────────────────────────────
run_test(
    "Git: Set up git and make a conventional commit",
    "Initialize a git repository in the current project, create a .gitignore file (include .env, __pycache__, *.pyc, .venv, node_modules), stage the existing files, and create a commit with a proper conventional commit message for the files we've created. Use the terminal and git tools.",
    [
        ("Ran git init or status",     lambda r, _: "git" in r.lower() and ("init" in r.lower() or "status" in r.lower() or "commit" in r.lower())),
        ("Mentions .gitignore",        lambda r, _: ".gitignore" in r.lower() or "gitignore" in r.lower()),
        ("Uses conventional format",   lambda r, _: any(t in r.lower() for t in ["feat(", "fix(", "chore(", "docs(", "feat:", "fix:", "chore:"])),
        ("Describes what was done",    lambda r, _: len(r) > 200),
    ]
)


# ── TEST 7: Code review ──────────────────────────────────────────────────────
review_file = TEST_DIR / "database.py"
review_file.write_text('''def get_users(connection, filter=None):
    if filter:
        sql = "SELECT * FROM users WHERE " + filter
    else:
        sql = "SELECT * FROM users"
    cursor = connection.cursor()
    cursor.execute(sql)
    users = []
    for row in cursor.fetchall():
        users.append(row)
    return users

def save_user(connection, user):
    connection.execute("INSERT INTO users VALUES ('" + user["name"] + "', '" + user["email"] + "')")
    connection.commit()
    
def process_users():
    import sqlite3
    conn = sqlite3.connect("production.db")
    users = get_users(conn)
    for u in users:
        print(u)
''', encoding="utf-8")

run_test(
    "Code Review: Review and rewrite database.py",
    "Read database.py, do a thorough code review identifying all issues, then rewrite it as database_fixed.py with all problems fixed. Issues to look for: SQL injection, poor error handling, connection management, hardcoded production DB path, type hints missing, no docstrings.",
    [
        ("Read the file",              lambda r, _: "sql inject" in r.lower() or "connection" in r.lower() or "database" in r.lower()),
        ("Found SQL injection",        lambda r, _: "sql" in r.lower() and ("inject" in r.lower() or "paramet" in r.lower())),
        ("Created fixed version",      lambda r, _: (TEST_DIR / "database_fixed.py").exists()),
        ("Fixed version uses params",  lambda r, _: not (TEST_DIR / "database_fixed.py").exists() or "?" in (TEST_DIR / "database_fixed.py").read_text(encoding="utf-8", errors="replace") or "parameterized" in r.lower()),
        ("Mentions error handling",    lambda r, _: "error" in r.lower() or "exception" in r.lower() or "try" in r.lower()),
    ]
)


# ── TEST 8: Testing ──────────────────────────────────────────────────────────
if (TEST_DIR / "utils" / "paginate.py").exists():
    run_test(
        "Testing: Write tests for paginate.py",
        "Read utils/paginate.py and write comprehensive pytest tests for it. Save as tests/test_paginate.py. Cover: normal pagination, first page, last page, empty list, page_size=1, invalid page numbers. Use create_file.",
        [
            ("Test file created",      lambda r, _: (TEST_DIR / "tests" / "test_paginate.py").exists()),
            ("Uses pytest",            lambda r, _: "pytest" in r.lower() or "def test_" in r),
            ("Tests edge cases",       lambda r, _: "empty" in r.lower() or "invalid" in r.lower() or "first" in r.lower()),
            ("Multiple test cases",    lambda r, _: r.count("def test_") >= 3 or ((TEST_DIR / "tests" / "test_paginate.py").exists() and (TEST_DIR / "tests" / "test_paginate.py").read_text(encoding="utf-8", errors="replace").count("def test_") >= 3)),
        ]
    )


# ── FINAL REPORT ─────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("FORGEAI TEST RESULTS")
print("=" * 60)

total_score = sum(r["score"] for r in RESULTS)
total_possible = sum(r["total"] for r in RESULTS)
overall_pct = int(total_score / total_possible * 100) if total_possible else 0

for r in RESULTS:
    pct = int(r["pct"]) if str(r["pct"]).isdigit() else 0
    bar = "#" * (pct // 10) + "." * (10 - pct // 10)
    print(f"  [{bar}] {r['pct']:3d}%  {r['name']}")

print()
print(f"OVERALL: {total_score}/{total_possible} ({overall_pct}%)")
print(f"Tests run: {len(RESULTS)}")

# List created files
print()
print("Files created by ForgeAI:")
for f in sorted(TEST_DIR.rglob("*")):
    if f.is_file():
        rel = f.relative_to(TEST_DIR)
        print(f"  {rel}  ({f.stat().st_size:,} bytes)")

if overall_pct >= 70:
    print(f"\nVERDICT: READY ({overall_pct}%) — Capable enough for Cambric developer use.")
elif overall_pct >= 50:
    print(f"\nVERDICT: ACCEPTABLE ({overall_pct}%) — Useful for simpler tasks, needs guidance on complex ones.")
else:
    print(f"\nVERDICT: LIMITED ({overall_pct}%) — Model too small for autonomous multi-domain work.")
