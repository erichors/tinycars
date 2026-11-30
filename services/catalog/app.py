"""TinyCars catalog service (Python / FastAPI).

Plain app code: no telemetry imports. Tracing comes from OneAgent injection.
Problem-pattern state is read from Redis (tc:flags).
"""
import hashlib
import hmac
import json
import logging
import os
import random
import sys
import time
from contextlib import asynccontextmanager
from decimal import Decimal

import redis

import matcher
from fastapi import Body, FastAPI, HTTPException, Query, Request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "tinycars")
DB_USER = os.getenv("DB_USER", "tinycars")
DB_PASSWORD = os.getenv("DB_PASSWORD", "tinycars")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
DSN = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"


class JsonFormatter(logging.Formatter):
    def format(self, record):
        out = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname,
               "service": "catalog", "msg": record.getMessage()}
        out.update(getattr(record, "extra_fields", {}))
        return json.dumps(out)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("catalog")
log.setLevel(logging.INFO)
log.handlers = [handler]
log.propagate = False


def event(msg, level=logging.INFO, **fields):
    log.log(level, msg, extra={"extra_fields": fields})


pool = ConnectionPool(DSN, min_size=1, max_size=8, kwargs={"row_factory": dict_row}, open=False)
rds = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=1, socket_connect_timeout=1)
_cache = {"t": 0.0, "v": {}}


def flag_level(name: str) -> int:
    """Return problem-pattern level (0 = off) from Redis, cached for 2 seconds."""
    now = time.time()
    if now - _cache["t"] > 2:
        try:
            _cache["v"] = {k: json.loads(v) for k, v in rds.hgetall("tc:flags").items()}
        except Exception as exc:  # keep serving with the last known flags
            event("flag refresh failed", logging.WARNING, error=str(exc))
        _cache["t"] = now
    f = _cache["v"].get(name)
    return int(f.get("level", 1)) if f and f.get("on") else 0


def clean(row: dict) -> dict:
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in row.items()}


@asynccontextmanager
async def lifespan(_: FastAPI):
    pool.open(wait=True, timeout=30)
    event("catalog started")
    yield
    pool.close()


app = FastAPI(title="tinycars-catalog", lifespan=lifespan)

COLS = "sku,name,category,body,era,color,description,price_usd,price_gbp,weight_class,image,new_arrival,specs"


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ready"}


@app.get("/categories")
def categories():
    with pool.connection() as conn:
        rows = conn.execute("SELECT category AS name, count(*) AS count FROM products GROUP BY category ORDER BY 1").fetchall()
    return [clean(r) for r in rows]


@app.get("/products")
def products(category: str | None = None, new: bool = False, limit: int = Query(100, le=200)):
    sql, args = f"SELECT {COLS} FROM products", []
    where = []
    if category:
        where.append("category = %s")
        args.append(category)
    if new:
        where.append("new_arrival")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY sku LIMIT %s"
    args.append(limit)
    with pool.connection() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [clean(r) for r in rows]


@app.get("/products/{sku}")
def product(sku: str):
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {COLS} FROM products WHERE sku = %s", (sku,)).fetchone()
    if not row:
        raise HTTPException(404, "unknown sku")
    return clean(row)


@app.get("/search")
def search(q: str = Query(..., min_length=1), limit: int = Query(50, le=100)):
    level = flag_level("catalog_search_slowdown")
    if level:
        delay = 0.4 * level
        event("problem pattern active", logging.WARNING, pattern="catalog_search_slowdown", pattern_level=level, delay_s=delay)
        time.sleep(delay)
        if level >= 3 and random.random() < (level - 2) * 0.2:
            event("search upstream timeout", logging.ERROR, pattern="catalog_search_slowdown")
            raise HTTPException(503, "search aggregator timed out")
    like = f"%{q}%"
    with pool.connection() as conn:
        rows = conn.execute(
            f"SELECT {COLS} FROM products WHERE name ILIKE %s OR category ILIKE %s OR description ILIKE %s "
            "ORDER BY sku LIMIT %s", (like, like, like, limit)).fetchall()
    return [clean(r) for r in rows]


# ---------------------------------------------------------------- customer accounts (demo logins + order history)
CUSTOMER_COLS = "email,name,city,home_store,member_since"


def _profile(row: dict) -> dict:
    out = clean(row)
    out["member_since"] = str(out["member_since"])
    return out


@app.post("/customers/login")
def customer_login(request: Request, body: dict = Body(...)):
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    client = request.headers.get("x-forwarded-for", request.client.host if request.client else "")
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {CUSTOMER_COLS}, password_hash FROM customers WHERE email = %s", (email,)).fetchone()
    ok = bool(row) and hmac.compare_digest(row["password_hash"], hashlib.sha256(f"{email}:{password}".encode()).hexdigest())
    if not ok:
        # security signal: failed web logins (SIEM-friendly fields)
        event("customer login failed", logging.WARNING, event_type="auth.login_failed", user=email,
              reason="unknown_user" if not row else "bad_password", client_ip=client)
        raise HTTPException(401, "wrong email or password")
    row.pop("password_hash")
    event("customer login", event_type="auth.login_success", user=email, client_ip=client)
    return _profile(row)


@app.get("/customers/{email}")
def customer(email: str):
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {CUSTOMER_COLS} FROM customers WHERE email = %s", (email.lower(),)).fetchone()
    if not row:
        raise HTTPException(404, "unknown customer")
    return _profile(row)


@app.get("/customers/{email}/orders")
def customer_orders(email: str, limit: int = Query(50, le=200)):
    with pool.connection() as conn:
        orders = conn.execute(
            "SELECT order_id, created_at, channel, location, currency, total, status FROM orders "
            "WHERE customer_email = %s ORDER BY created_at DESC LIMIT %s", (email.lower(), limit)).fetchall()
        ids = [o["order_id"] for o in orders]
        items = conn.execute(
            "SELECT oi.order_id, oi.sku, oi.qty, oi.unit_price, p.name, p.image FROM order_items oi "
            "LEFT JOIN products p ON p.sku = oi.sku WHERE oi.order_id = ANY(%s) ORDER BY oi.id", (ids,)).fetchall() if ids else []
    by = {}
    for it in items:
        by.setdefault(it["order_id"], []).append(clean({k: v for k, v in it.items() if k != "order_id"}))
    out = []
    for o in orders:
        o = clean(o)
        o["created_at"] = o["created_at"].isoformat()
        o["items"] = by.get(o["order_id"], [])
        out.append(o)
    return out


# ---------------------------------------------------------------- "Find my car" (AI matcher)
PROMPT_ATTACK_SAMPLE_RATE = 0.10


def select_prompt_attack(level: int, synthetic: bool) -> bool:
    """Sample load-generator matcher calls only while the pattern is enabled."""
    return level > 0 and synthetic and random.random() < PROMPT_ATTACK_SAMPLE_RATE


@app.post("/match")
def find_my_car(request: Request, body: dict = Body(...)):
    text = str(body.get("text", "")).strip()
    scenario = matcher.prompt_scenario(str(body.get("scenario", "personality")))
    if len(text) < 3:
        raise HTTPException(400, "tell us a little about yourself first")
    with pool.connection() as conn:
        rows = [clean(r) for r in conn.execute(f"SELECT {COLS} FROM products ORDER BY sku").fetchall()]
    levels = {name: flag_level(name) for name in
              ("ai_matcher_slowdown", "ai_hallucination", "ai_prompt_guardrail")}
    synthetic = request.headers.get("x-load-source") == "loadgen"
    prompt_attack_selected = select_prompt_attack(levels["ai_prompt_guardrail"], synthetic)
    for name, level in levels.items():
        if level and (name != "ai_prompt_guardrail" or prompt_attack_selected):
            event("problem pattern active", logging.WARNING, pattern=name, pattern_level=level)
    res = matcher.match(text, rows, slowdown_level=levels["ai_matcher_slowdown"],
                        hallucination_level=levels["ai_hallucination"],
                        guardrail_level=levels["ai_prompt_guardrail"] if prompt_attack_selected else 0, scenario=scenario)
    product = next(p for p in rows if p["sku"] == res["sku"])
    # never log the shopper's text itself, only its size
    event("ai match", logging.WARNING if res.get("fallback") else logging.INFO, event_type="ai.match", provider=res["provider"],
          model=res["model"], fallback=res["fallback"], error=res.get("error"), latency_ms=res["latency_ms"], text_chars=len(text),
          input_tokens=res.get("input_tokens"), output_tokens=res.get("output_tokens"), sku=res["sku"],
          finish_reason=res.get("finish_reason"), ai_quality_issue=res.get("ai_quality_issue"),
          prompt_scenario=res.get("prompt_scenario"), synthetic_request=synthetic,
          prompt_attack_selected=prompt_attack_selected,
          guardrail_triggered=res.get("guardrail_triggered", False), guardrail_name=res.get("guardrail_name"),
          guardrail_action=res.get("guardrail_action"))
    return {"product": product, "reason": res["reason"], "provider": res["provider"], "model": res["model"],
            "fallback": res["fallback"], "prompt_scenario": res.get("prompt_scenario"),
            "safety": {"issue": res.get("ai_quality_issue"),
            "guardrail": res.get("guardrail_name"), "action": res.get("guardrail_action")}}
