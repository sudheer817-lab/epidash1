"""Authentication, role/permission matrix, geography scope, request context and audit logging."""
from __future__ import annotations
import hashlib, json, secrets, time
from dataclasses import dataclass
from datetime import datetime
from fastapi import Depends, Header, HTTPException, Request
from . import db
from .config import SESSION_HOURS, AI_RATE_LIMIT_PER_MIN

# PRD section 2: permissions are deny-by-default and enforced on the server.
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"data.view", "report.read"},
    "analyst": {"data.view", "small_cells.view", "analysis.create", "ai.ask", "forecast.run", "signal.assign",
                "signal.dismiss", "report.draft", "report.read", "data.export", "views.save"},
    "approver": {"data.view", "small_cells.view", "analysis.create", "ai.ask", "forecast.run", "signal.assign",
                 "signal.dismiss", "signal.verify", "signal.close", "signal.reopen", "rule.manage", "report.draft",
                 "report.read", "report.approve", "data.export", "views.save"},
    "steward": {"data.view", "small_cells.view", "data.import", "data.publish", "source.detail", "data.export", "report.read"},
    # Administrators manage access/policy but get NO automatic access to health data.
    "admin": {"admin.users", "audit.view"},
}

DEMO_USERS = [
    # username, display name, role, scope (None = all geographies)
    ("viewer", "Vera Viewer (Program administrator)", "viewer", None),
    ("analyst", "Anita Analyst (Epidemiologist)", "analyst", None),
    ("analyst_krishna", "Kiran (District analyst: Krishna + Guntur)", "analyst", ["AP06", "AP07"]),
    ("approver", "Dr. Arjun Approver (Surveillance lead)", "approver", None),
    ("steward", "Sita Steward (Data steward)", "steward", None),
    ("admin", "Adi Admin (Workspace administrator)", "admin", []),
]

SESSIONS: dict[str, dict] = {}
_RATE: dict[str, list[float]] = {}


def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000).hex()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class User:
    username: str
    display_name: str
    role: str
    perms: set
    scope: list | None  # None = all geographies; list = allowed geography codes


def load_user(username: str) -> User | None:
    row = db.fetch_one("SELECT * FROM users WHERE username=?", (username,))
    if not row or not row["active"]:
        return None
    scope = json.loads(row["scope_json"]) if row["scope_json"] else None
    return User(row["username"], row["display_name"], row["role"], set(ROLE_PERMISSIONS.get(row["role"], set())), scope)


def login(username: str, password: str) -> str | None:
    row = db.fetch_one("SELECT * FROM users WHERE username=?", (username,))
    if not row or not row["active"]:
        return None
    if not secrets.compare_digest(hash_password(password, row["salt"]), row["password_hash"]):
        return None
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = {"username": username, "expires": time.time() + SESSION_HOURS * 3600}
    return token


class Ctx:
    def __init__(self, user: User, request_id: str, token: str):
        self.user, self.request_id, self.token = user, request_id, token

    def audit(self, action: str, resource: str = "", detail: str = ""):
        audit_log(self.user.username, self.user.role, action, resource, detail, self.request_id)


def audit_log(username, role, action, resource="", detail="", correlation_id=""):
    db.execute("INSERT INTO audit(ts,username,role,action,resource,detail,correlation_id) VALUES (?,?,?,?,?,?,?)",
               (now_iso(), username, role, action, resource, str(detail)[:500], correlation_id))


def get_ctx(request: Request, authorization: str | None = Header(default=None)) -> Ctx:
    rid = getattr(request.state, "request_id", "")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    sess = SESSIONS.get(token)
    if not sess or sess["expires"] < time.time():
        SESSIONS.pop(token, None)
        raise HTTPException(401, "Session expired or invalid. Please sign in again.")
    user = load_user(sess["username"])  # re-read every request => role/scope revocation is immediate
    if not user:
        SESSIONS.pop(token, None)
        raise HTTPException(401, "Account disabled.")
    return Ctx(user, rid, token)


def require(*perms: str):
    def dep(ctx: Ctx = Depends(get_ctx)) -> Ctx:
        if not any(p in ctx.user.perms for p in perms):
            ctx.audit("access.denied", "/".join(perms))
            raise HTTPException(403, f"Your role ({ctx.user.role}) is not permitted to do this.")
        return ctx
    return dep


def scope_key(user: User) -> str:
    return "ALL" if user.scope is None else ",".join(sorted(user.scope))


def scope_covers(user: User, key: str) -> bool:
    if user.scope is None:
        return True
    if key == "ALL":
        return False
    return set(key.split(",")) <= set(user.scope)


def check_geographies(user: User, codes: list[str] | None) -> list[str] | None:
    """Return the list of geographies the request may read; 403 if any requested code is out of scope."""
    if codes:
        if user.scope is not None and not set(codes) <= set(user.scope):
            raise HTTPException(403, "One or more requested areas are outside your assigned geography.")
        return codes
    return user.scope


def rate_limit(ctx: Ctx, bucket: str, limit: int = AI_RATE_LIMIT_PER_MIN):
    now = time.time()
    key = f"{ctx.token}:{bucket}"
    hits = [t for t in _RATE.get(key, []) if now - t < 60]
    if len(hits) >= limit:
        raise HTTPException(429, "Too many requests. Please wait a minute and retry.")
    hits.append(now)
    _RATE[key] = hits
