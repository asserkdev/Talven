"""
ForgeAI Coding Knowledge Base

A structured, queryable database of elite coding patterns, security practices,
auth flows, Git/GitHub workflows, crypto patterns, and testing strategies.

Any model — regardless of training data — can query this database to get
accurate, current best-practice guidance. This is the primary mechanism
for making a small 4B model produce expert-quality code at professional standards.

The database is organized into domains. Each entry has:
  - pattern: the practice name
  - description: what it is and why it matters
  - code: a concrete implementation example
  - antipattern: what NOT to do
  - tags: for search/retrieval
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "knowledge_base.json"


# ─────────────────────────────────────────────────────────────────────────────
# Built-in knowledge entries
# ─────────────────────────────────────────────────────────────────────────────

BUILTIN_KNOWLEDGE: List[Dict] = [

    # ── SECURITY ──────────────────────────────────────────────────────────────

    {
        "domain": "security",
        "pattern": "Password Hashing with bcrypt",
        "description": "Never store plaintext passwords. Always hash with bcrypt (work factor >= 12). bcrypt is slow by design — that's the security property.",
        "code": """import bcrypt

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode(), salt).decode()

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())""",
        "antipattern": "NEVER: hashlib.md5(password), hashlib.sha256(password), storing plaintext",
        "tags": ["security", "password", "hashing", "bcrypt", "auth"],
    },

    {
        "domain": "security",
        "pattern": "JWT Authentication",
        "description": "Use short-lived access tokens (15 min) + long-lived refresh tokens (7 days). Always verify signature. Never put sensitive data in JWT payload — it's base64 not encrypted.",
        "code": """import jwt, secrets
from datetime import datetime, timedelta, timezone

SECRET_KEY = secrets.token_hex(32)  # store in env, never hardcode
ALGORITHM = "HS256"

def create_access_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        "iat": datetime.now(timezone.utc),
        "type": "access",
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

def create_refresh_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
        "iat": datetime.now(timezone.utc),
        "type": "refresh",
        "jti": secrets.token_hex(16),  # unique token ID for revocation
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

def verify_token(token: str, token_type: str = "access") -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != token_type:
            raise ValueError("Wrong token type")
        return payload
    except jwt.ExpiredSignatureError:
        raise ValueError("Token expired")
    except jwt.InvalidTokenError as e:
        raise ValueError(f"Invalid token: {e}")""",
        "antipattern": "NEVER: store tokens in localStorage (use httpOnly cookies), never use alg:none, never put passwords/secrets in payload",
        "tags": ["security", "jwt", "auth", "tokens", "authentication"],
    },

    {
        "domain": "security",
        "pattern": "Environment Variables for Secrets",
        "description": "Never hardcode API keys, secrets, or credentials in source code. Use environment variables. Use .env files locally (never commit them). Use secrets managers in production.",
        "code": """import os
from pathlib import Path

# Load .env in development
def load_env(env_file: str = ".env") -> None:
    p = Path(env_file)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

def require_env(key: str) -> str:
    value = os.environ.get(key)
    if not value:
        raise RuntimeError(f"Required environment variable {key!r} is not set")
    return value

# Usage
DATABASE_URL = require_env("DATABASE_URL")
JWT_SECRET   = require_env("JWT_SECRET")
GITHUB_TOKEN = require_env("GITHUB_TOKEN")""",
        "antipattern": "NEVER: api_key = 'sk-abc123' in source, NEVER commit .env files, NEVER log secret values",
        "tags": ["security", "secrets", "env", "config", "credentials"],
    },

    {
        "domain": "security",
        "pattern": "SQL Injection Prevention",
        "description": "Always use parameterized queries. Never concatenate user input into SQL strings.",
        "code": """# SAFE: parameterized query
import sqlite3

def get_user(db: sqlite3.Connection, username: str) -> dict | None:
    cursor = db.execute(
        "SELECT id, email FROM users WHERE username = ?",
        (username,)  # tuple — always parameterized
    )
    row = cursor.fetchone()
    return dict(row) if row else None

# With SQLAlchemy ORM (also safe):
from sqlalchemy.orm import Session
def get_user_orm(db: Session, user_id: int):
    return db.query(User).filter(User.id == user_id).first()""",
        "antipattern": """NEVER: f"SELECT * FROM users WHERE username = '{username}'"
NEVER: cursor.execute("SELECT * FROM users WHERE id = " + user_id)""",
        "tags": ["security", "sql", "injection", "database", "parameterized"],
    },

    {
        "domain": "security",
        "pattern": "Input Validation",
        "description": "Validate and sanitize all user input. Use Pydantic for Python APIs. Never trust client-side validation alone.",
        "code": """from pydantic import BaseModel, EmailStr, field_validator, constr
import re

class UserRegistration(BaseModel):
    username: constr(min_length=3, max_length=30, pattern=r'^[a-zA-Z0-9_]+$')
    email: EmailStr
    password: constr(min_length=8, max_length=128)

    @field_validator('password')
    @classmethod
    def password_strength(cls, v: str) -> str:
        if not re.search(r'[A-Z]', v):
            raise ValueError('Password must contain an uppercase letter')
        if not re.search(r'[0-9]', v):
            raise ValueError('Password must contain a digit')
        return v

class ProjectCreate(BaseModel):
    name: constr(min_length=1, max_length=100)
    description: constr(max_length=2000) = ""
    is_private: bool = True""",
        "antipattern": "NEVER: use raw request data without validation, NEVER trust Content-Type header alone",
        "tags": ["security", "validation", "pydantic", "input", "sanitization"],
    },

    {
        "domain": "security",
        "pattern": "Rate Limiting",
        "description": "Protect authentication endpoints with rate limiting. Prevent brute force attacks.",
        "code": """# FastAPI with slowapi
from slowapi import Limiter
from slowapi.util import get_remote_address
from fastapi import Request

limiter = Limiter(key_func=get_remote_address)

@app.post("/auth/login")
@limiter.limit("5/minute")  # 5 attempts per minute per IP
async def login(request: Request, credentials: LoginCredentials):
    user = await authenticate(credentials.email, credentials.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {"access_token": create_access_token(user.id)}

# Also add: account lockout after N failed attempts
# Redis-based distributed rate limiting for multi-server deployments""",
        "antipattern": "NEVER: allow unlimited auth attempts, NEVER return different error messages for 'user not found' vs 'wrong password' (timing attacks)",
        "tags": ["security", "rate-limiting", "brute-force", "auth", "fastapi"],
    },

    {
        "domain": "security",
        "pattern": "CORS Configuration",
        "description": "Configure CORS properly. Never use wildcard (*) in production with credentials.",
        "code": """from fastapi.middleware.cors import CORSMiddleware

ALLOWED_ORIGINS = [
    "https://app.example.com",
    "https://example.com",
    # Add localhost only in development
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=["Authorization", "Content-Type"],
)""",
        "antipattern": "NEVER: allow_origins=['*'] with allow_credentials=True — this is a security vulnerability",
        "tags": ["security", "cors", "api", "headers", "web"],
    },

    # ── AUTHENTICATION ────────────────────────────────────────────────────────

    {
        "domain": "auth",
        "pattern": "OAuth2 / Social Login",
        "description": "Implement OAuth2 with PKCE for public clients. Use state parameter to prevent CSRF. Never expose client_secret in frontend code.",
        "code": """import secrets, hashlib, base64

def generate_pkce():
    code_verifier = secrets.token_urlsafe(96)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b'=').decode()
    return code_verifier, code_challenge

def build_auth_url(client_id: str, redirect_uri: str, scopes: list) -> dict:
    state = secrets.token_hex(16)
    code_verifier, code_challenge = generate_pkce()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    # Store state + code_verifier in server-side session
    return {"url_params": params, "state": state, "verifier": code_verifier}""",
        "antipattern": "NEVER: skip state validation (CSRF), NEVER use implicit flow, NEVER store client_secret in JS",
        "tags": ["auth", "oauth2", "pkce", "social-login", "security"],
    },

    {
        "domain": "auth",
        "pattern": "Session Management",
        "description": "Secure session configuration. Rotate session IDs on privilege change. Set proper cookie flags.",
        "code": """# FastAPI with secure sessions
from fastapi import Response

def set_auth_cookie(response: Response, token: str, is_production: bool = True):
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,       # JS cannot read it
        secure=is_production, # HTTPS only in production
        samesite="lax",      # CSRF protection
        max_age=900,         # 15 minutes
        path="/",
    )

def clear_auth_cookie(response: Response):
    response.delete_cookie(key="access_token", path="/")

# Always invalidate old session on login (session fixation prevention)
async def login_user(db, credentials, response: Response):
    user = await verify_credentials(db, credentials)
    new_token = create_access_token(user.id)
    set_auth_cookie(response, new_token)
    return {"user_id": user.id}""",
        "antipattern": "NEVER: store JWT in localStorage (XSS vulnerable), NEVER use session IDs that don't rotate",
        "tags": ["auth", "session", "cookies", "security", "httponly"],
    },

    {
        "domain": "auth",
        "pattern": "Role-Based Access Control (RBAC)",
        "description": "Implement RBAC with clear permission checks. Use decorators or middleware. Check permissions server-side always.",
        "code": """from enum import Enum
from functools import wraps
from fastapi import HTTPException, Depends

class Role(str, Enum):
    ADMIN = "admin"
    DEVELOPER = "developer"
    VIEWER = "viewer"

ROLE_PERMISSIONS = {
    Role.ADMIN: {"read", "write", "delete", "manage_users"},
    Role.DEVELOPER: {"read", "write"},
    Role.VIEWER: {"read"},
}

def require_permission(permission: str):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, current_user=Depends(get_current_user), **kwargs):
            user_permissions = ROLE_PERMISSIONS.get(current_user.role, set())
            if permission not in user_permissions:
                raise HTTPException(
                    status_code=403,
                    detail=f"Permission '{permission}' required"
                )
            return await func(*args, current_user=current_user, **kwargs)
        return wrapper
    return decorator

@app.delete("/projects/{project_id}")
@require_permission("delete")
async def delete_project(project_id: int, current_user=Depends(get_current_user)):
    ...
""",
        "antipattern": "NEVER: check roles only on frontend, NEVER use user-supplied role values without validation",
        "tags": ["auth", "rbac", "permissions", "roles", "access-control"],
    },

    # ── GIT / GITHUB ──────────────────────────────────────────────────────────

    {
        "domain": "git",
        "pattern": "Git Branch Strategy (GitHub Flow)",
        "description": "Use GitHub Flow for web projects: main is always deployable, feature branches for all work, PRs for review, squash merge to keep history clean.",
        "code": """# Standard GitHub Flow workflow:

# 1. Create feature branch from main
git checkout main && git pull origin main
git checkout -b feature/user-authentication

# 2. Make small, focused commits
git add src/auth/
git commit -m "feat(auth): add JWT token generation

- Implement create_access_token with 15min expiry
- Add create_refresh_token with 7 day expiry
- Include token type claim for validation"

# 3. Push and open PR
git push -u origin feature/user-authentication
# PR title: "feat(auth): implement JWT authentication"

# 4. After review and CI passes:
# Squash and merge (keeps main history clean)

# 5. Delete branch after merge
git branch -d feature/user-authentication""",
        "antipattern": "NEVER: commit directly to main, NEVER force push to shared branches, NEVER merge without PR review on team projects",
        "tags": ["git", "github", "branching", "workflow", "pr"],
    },

    {
        "domain": "git",
        "pattern": "Conventional Commits",
        "description": "Use conventional commit format for all commits. Enables automated changelogs and semantic versioning.",
        "code": """# Format: type(scope): description
#
# Types:
#   feat     - new feature (minor version bump)
#   fix      - bug fix (patch version bump)
#   docs     - documentation only
#   style    - formatting, no logic change
#   refactor - code change without feat/fix
#   test     - adding/updating tests
#   chore    - build process, dependencies
#   perf     - performance improvement
#   ci       - CI/CD changes
#   BREAKING CHANGE in footer = major version bump

# Examples:
git commit -m "feat(api): add user registration endpoint"
git commit -m "fix(auth): handle expired token refresh correctly"
git commit -m "docs(readme): update local setup instructions"
git commit -m "test(auth): add JWT validation test cases"
git commit -m "feat(billing)!: switch to Stripe v2 API

BREAKING CHANGE: payment_method_id replaces card_token in all requests"
""",
        "antipattern": "NEVER: 'fixed stuff', 'WIP', 'asdfasdf' as commit messages — unreadable history kills team velocity",
        "tags": ["git", "commits", "conventional-commits", "changelog", "versioning"],
    },

    {
        "domain": "git",
        "pattern": "GitHub Actions CI/CD",
        "description": "Automate tests, linting, and deployment with GitHub Actions. Run on every PR and push to main.",
        "code": """# .github/workflows/ci.yml
name: CI

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: "pip"

      - name: Install dependencies
        run: pip install -r requirements.txt

      - name: Run linter
        run: ruff check src/ tests/

      - name: Run type checker
        run: mypy src/ --ignore-missing-imports

      - name: Run tests
        run: pytest tests/ -v --cov=src --cov-report=xml
        env:
          DATABASE_URL: ${{ secrets.TEST_DATABASE_URL }}
          JWT_SECRET: ${{ secrets.TEST_JWT_SECRET }}

      - name: Upload coverage
        uses: codecov/codecov-action@v4""",
        "antipattern": "NEVER: store secrets in workflow YAML, NEVER skip tests on main, NEVER deploy without passing CI",
        "tags": ["github", "ci", "actions", "automation", "testing", "deployment"],
    },

    {
        "domain": "git",
        "pattern": "GitHub Secrets Management",
        "description": "Store all secrets in GitHub repository or organization secrets. Access via environment variables in workflows.",
        "code": """# In GitHub: Settings > Secrets and variables > Actions
# Add: DATABASE_URL, JWT_SECRET, API_KEY, etc.

# In workflow:
env:
  DATABASE_URL: ${{ secrets.DATABASE_URL }}
  JWT_SECRET: ${{ secrets.JWT_SECRET }}

# For environment-specific deployments:
jobs:
  deploy:
    environment: production  # uses production environment secrets
    steps:
      - name: Deploy
        env:
          API_KEY: ${{ secrets.PROD_API_KEY }}
        run: ./deploy.sh

# GitHub CLI to set secrets:
# gh secret set JWT_SECRET --body "$(openssl rand -hex 32)"
# gh secret set DATABASE_URL < .env.production""",
        "antipattern": "NEVER: hardcode secrets in workflow files, NEVER print secrets with echo in CI, NEVER use the same secret for dev/staging/production",
        "tags": ["github", "secrets", "security", "ci", "environment"],
    },

    {
        "domain": "git",
        "pattern": "Pull Request Best Practices",
        "description": "Keep PRs small and focused. One feature or fix per PR. Write clear descriptions. Link issues. Request specific reviewers.",
        "code": """# .github/pull_request_template.md
## Summary
Brief description of what this PR does and why.

## Changes
- [ ] Added X
- [ ] Modified Y
- [ ] Fixed Z

## Testing
- [ ] Unit tests added/updated
- [ ] Integration tests pass
- [ ] Manually tested: describe what you tested

## Related Issues
Closes #123

## Screenshots (if UI change)

## Checklist
- [ ] No secrets or credentials in code
- [ ] No console.log / print debug statements
- [ ] Documentation updated if needed
- [ ] Breaking changes noted in description""",
        "antipattern": "NEVER: open PRs with 50+ files changed, NEVER merge your own PRs without review on team projects",
        "tags": ["github", "pr", "review", "workflow", "collaboration"],
    },

    {
        "domain": "git",
        "pattern": ".gitignore Essentials",
        "description": "Always gitignore secrets, compiled files, and environment-specific configs before first commit.",
        "code": """# .gitignore — always commit this first

# Secrets & credentials
.env
.env.*
!.env.example
*.pem
*.key
*_secret*

# Python
__pycache__/
*.pyc
*.pyo
.venv/
venv/
*.egg-info/
dist/
build/
.pytest_cache/
.mypy_cache/
.ruff_cache/
htmlcov/
.coverage

# Node.js
node_modules/
dist/
.next/
.nuxt/

# IDEs
.vscode/settings.json
.idea/
*.swp

# OS
.DS_Store
Thumbs.db

# Project-specific
data/*.db
data/*.sqlite
logs/*.log
uploads/""",
        "antipattern": "NEVER: commit .env files, NEVER commit node_modules, NEVER commit compiled binaries (use releases)",
        "tags": ["git", "gitignore", "security", "setup"],
    },

    # ── CRYPTO / CRYPTOGRAPHY ─────────────────────────────────────────────────

    {
        "domain": "crypto",
        "pattern": "Generating Secure Secrets",
        "description": "Use secrets module (not random) for all security-sensitive random values. secrets is cryptographically secure.",
        "code": """import secrets
import string

# API keys and tokens
def generate_api_key(prefix: str = "") -> str:
    token = secrets.token_urlsafe(32)
    return f"{prefix}_{token}" if prefix else token

# Password reset tokens
def generate_reset_token() -> str:
    return secrets.token_hex(32)  # 64 char hex string

# Verification codes (6-digit numeric)
def generate_otp() -> str:
    return str(secrets.randbelow(1000000)).zfill(6)

# Random string with custom alphabet
def generate_id(length: int = 12) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))

# Timing-safe comparison (prevents timing attacks)
def safe_compare(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())""",
        "antipattern": "NEVER: random.random(), random.randint() for security purposes — these are NOT cryptographically secure",
        "tags": ["crypto", "security", "secrets", "tokens", "random"],
    },

    {
        "domain": "crypto",
        "pattern": "Data Encryption at Rest",
        "description": "Encrypt sensitive data before storing. Use Fernet (symmetric) for internal data, asymmetric for data shared externally.",
        "code": """from cryptography.fernet import Fernet
import os, base64
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

def derive_key(password: str, salt: bytes = None) -> tuple[bytes, bytes]:
    if salt is None:
        salt = os.urandom(16)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480000)
    key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
    return key, salt

class DataEncryptor:
    def __init__(self, secret_key: str):
        key, self.salt = derive_key(secret_key)
        self.fernet = Fernet(key)

    def encrypt(self, data: str) -> str:
        return self.fernet.encrypt(data.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self.fernet.decrypt(token.encode()).decode()

# Usage — never hardcode the key:
encryptor = DataEncryptor(os.environ["ENCRYPTION_KEY"])
encrypted = encryptor.encrypt("sensitive user data")
original  = encryptor.decrypt(encrypted)""",
        "antipattern": "NEVER: use AES-ECB mode, NEVER reuse IVs/nonces, NEVER roll your own crypto algorithm",
        "tags": ["crypto", "encryption", "fernet", "security", "data"],
    },

    # ── TESTING ───────────────────────────────────────────────────────────────

    {
        "domain": "testing",
        "pattern": "Test Structure (AAA Pattern)",
        "description": "Arrange-Act-Assert. Every test should be independent, fast, and clearly named. Use fixtures for setup.",
        "code": """import pytest
from unittest.mock import MagicMock, patch

# Naming: test_[unit]_[scenario]_[expected_result]
class TestUserAuth:
    def test_login_valid_credentials_returns_token(self, db, user_factory):
        # ARRANGE
        user = user_factory(email="test@example.com", password="SecurePass1!")

        # ACT
        result = login(db, email="test@example.com", password="SecurePass1!")

        # ASSERT
        assert result["access_token"] is not None
        assert result["token_type"] == "bearer"

    def test_login_wrong_password_raises_401(self, db, user_factory):
        user = user_factory(email="test@example.com", password="correct")

        with pytest.raises(HTTPException) as exc_info:
            login(db, email="test@example.com", password="wrong")

        assert exc_info.value.status_code == 401

    def test_login_nonexistent_user_raises_401(self, db):
        # Same error as wrong password — don't leak which is wrong
        with pytest.raises(HTTPException) as exc_info:
            login(db, email="noone@example.com", password="any")
        assert exc_info.value.status_code == 401

@pytest.fixture
def db():
    # In-memory SQLite for tests — never use production DB
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session""",
        "antipattern": "NEVER: use production database in tests, NEVER write tests that depend on other tests' state, NEVER use time.sleep in tests",
        "tags": ["testing", "pytest", "unit-tests", "fixtures", "aaa"],
    },

    {
        "domain": "testing",
        "pattern": "Mocking External Services",
        "description": "Mock all external services (APIs, email, storage) in tests. Tests must not make real network calls.",
        "code": """from unittest.mock import patch, MagicMock
import pytest

# Mock GitHub API calls
@patch("src.services.github.requests.post")
def test_create_repo_success(mock_post):
    mock_post.return_value = MagicMock(
        status_code=201,
        json=lambda: {"id": 123, "full_name": "example/my-repo", "html_url": "https://github.com/example/my-repo"}
    )

    result = create_github_repo(token="fake-token", name="my-repo", private=True)

    assert result["full_name"] == "example/my-repo"
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    assert call_kwargs.kwargs["json"]["private"] is True

# Mock email sending
@pytest.fixture(autouse=True)
def mock_email(mocker):
    return mocker.patch("src.services.email.send_email")

def test_registration_sends_verification_email(client, mock_email):
    client.post("/auth/register", json={"email": "new@example.com", "password": "Pass1!"})
    mock_email.assert_called_once()
    assert "new@example.com" in mock_email.call_args.kwargs["to"]""",
        "antipattern": "NEVER: make real HTTP calls in unit tests, NEVER use real API keys in test environments",
        "tags": ["testing", "mocking", "unit-tests", "external-services", "pytest"],
    },

    # ── CODE QUALITY ──────────────────────────────────────────────────────────

    {
        "domain": "code_quality",
        "pattern": "Error Handling in Python APIs",
        "description": "Centralized error handling. Never expose internal errors to clients. Log errors server-side.",
        "code": """from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import logging

logger = logging.getLogger(__name__)

class AppError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = "ERROR"):
        self.message = message
        self.status_code = status_code
        self.code = code
        super().__init__(message)

@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.code, "message": exc.message}
    )

@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception):
    # Log the real error server-side
    logger.exception(f"Unhandled error on {request.method} {request.url}: {exc}")
    # Return generic message to client — never expose internals
    return JSONResponse(
        status_code=500,
        content={"error": "INTERNAL_ERROR", "message": "An unexpected error occurred"}
    )

# Usage:
def get_user_or_404(db, user_id: int):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise AppError("User not found", status_code=404, code="USER_NOT_FOUND")
    return user""",
        "antipattern": "NEVER: return stack traces to clients, NEVER swallow exceptions silently, NEVER use generic 'Something went wrong' without logging",
        "tags": ["code-quality", "error-handling", "api", "fastapi", "logging"],
    },

    {
        "domain": "code_quality",
        "pattern": "Type Hints in Python",
        "description": "Use type hints everywhere. Run mypy in CI. Types make code self-documenting and catch bugs early.",
        "code": """from typing import Optional, List, Dict, Any, Union
from dataclasses import dataclass
from datetime import datetime

@dataclass
class Project:
    id: int
    name: str
    owner_id: int
    created_at: datetime
    is_private: bool = True
    tags: List[str] = None

    def __post_init__(self):
        if self.tags is None:
            self.tags = []

def create_project(
    db,
    name: str,
    owner_id: int,
    *,
    private: bool = True,
    tags: Optional[List[str]] = None,
) -> Project:
    ...

def get_projects(
    db,
    owner_id: int,
    *,
    include_archived: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> List[Project]:
    ...

# For complex return types, use TypedDict or dataclass
from typing import TypedDict

class AuthResponse(TypedDict):
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int""",
        "antipattern": "NEVER: use Any everywhere, NEVER ignore mypy errors without justification",
        "tags": ["code-quality", "types", "mypy", "python", "documentation"],
    },
]


# ─────────────────────────────────────────────────────────────────────────────
# KnowledgeBase class
# ─────────────────────────────────────────────────────────────────────────────

class KnowledgeBase:
    """
    Queryable coding knowledge database.

    Any agent can call query() to get relevant best-practice guidance
    for a given topic. Results include code examples and antipatterns.
    """

    def __init__(self):
        self._entries: List[Dict] = []
        self._load()

    def _load(self) -> None:
        """Load built-in entries plus any user-added entries from disk."""
        self._entries = list(BUILTIN_KNOWLEDGE)
        if DATA_FILE.exists():
            try:
                extras = json.loads(DATA_FILE.read_text(encoding="utf-8"))
                if isinstance(extras, list):
                    self._entries.extend(extras)
            except Exception:
                pass

    def query(self, topic: str, limit: int = 4, domains: Optional[List[str]] = None) -> List[Dict]:
        """
        Find the most relevant knowledge entries for a topic.
        Returns a list of entries sorted by relevance.
        """
        if not topic:
            return []

        topic_lower = topic.lower()
        # Split identifiers such as "FastAPIAuthService" and paths as well as
        # ordinary prose, so a smaller model gets useful standards for the stack
        # actually named in the task.
        topic_words = {word for word in re.split(r"[^a-z0-9+#.]+", topic_lower) if len(word) > 1}

        scored = []
        for entry in self._entries:
            if domains and entry.get("domain", "").lower() not in {item.lower() for item in domains}:
                continue
            score = 0
            # Domain match
            if entry.get("domain", "").lower() in topic_lower:
                score += 10
            # Tag matches
            for tag in entry.get("tags", []):
                if tag.lower() in topic_lower:
                    score += 5
                if tag.lower() in topic_words:
                    score += 3
            # Pattern name match
            pattern = entry.get("pattern", "").lower()
            for word in topic_words:
                if word in pattern:
                    score += 4
            # Description match
            desc = entry.get("description", "").lower()
            for word in topic_words:
                if len(word) > 3 and word in desc:
                    score += 1

            if score > 0:
                scored.append((score, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:limit]]

    def format_for_prompt(self, topic: str, max_chars: int = 2_200) -> str:
        """
        Format relevant knowledge entries as a concise prompt section.
        This is what gets injected into the AI's system prompt.

        Kept deliberately small: on a local 4B model every prompt
        token costs real time, so only the top entries with short
        snippets are injected — enough to steer standards, not
        enough to crowd out the task.
        """
        entries = self.query(topic, limit=2)
        if not entries:
            return ""

        lines = ["## Coding Standards (from knowledge base)"]
        for entry in entries:
            lines.append(f"\n### {entry['pattern']}")
            lines.append(entry["description"][:400])
            if entry.get("code"):
                # The knowledge base should guide implementation, not consume the
                # whole local model context with examples it might copy blindly.
                snippet = entry["code"].strip()[:350]
                lines.append(f"Example:\n```python\n{snippet}\n```")
            if entry.get("antipattern"):
                lines.append(f"**Avoid:** {entry['antipattern'][:200]}")
        return "\n".join(lines)[:max_chars]

    def add_entry(self, entry: Dict) -> None:
        """Add a custom knowledge entry and persist it."""
        required = {"domain", "pattern", "description"}
        if not required.issubset(entry.keys()):
            raise ValueError(f"Entry must have: {required}")
        self._entries.append(entry)
        self._persist_custom()

    def _persist_custom(self) -> None:
        """Save user-added entries (not built-ins) to disk."""
        custom = [e for e in self._entries if e not in BUILTIN_KNOWLEDGE]
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        DATA_FILE.write_text(
            json.dumps(custom, indent=2, ensure_ascii=False),
            encoding="utf-8"
        )

    def list_domains(self) -> List[str]:
        return sorted({e.get("domain", "") for e in self._entries if e.get("domain")})

    def get_domain(self, domain: str) -> List[Dict]:
        return [e for e in self._entries if e.get("domain") == domain]

    def __len__(self) -> int:
        return len(self._entries)


# Singleton instance
_kb: Optional[KnowledgeBase] = None

def get_knowledge_base() -> KnowledgeBase:
    global _kb
    if _kb is None:
        _kb = KnowledgeBase()
    return _kb
