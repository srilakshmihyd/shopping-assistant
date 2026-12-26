"""Sign up, sign in, and knowing who is asking."""

import hashlib
import hmac
import json
import re
import secrets
import time

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field, field_validator

from config import get_setting
from db import database, reading

SESSION_SECONDS = 30 * 24 * 3600
DEFAULT_SETTINGS = {
    "monthlyBudget": 500,
    "maxPerPurchase": 200,
    "sources": ["Amazon", "Google Shopping"],
    "hideOutOfStock": False,
    "notify": {"price": True, "restock": True, "payment": True, "delivery": True},
}

router = APIRouter(prefix="/api")


def hash_password(password, salt=None):
    """Passwords are never stored, only a scrambled form that can't be reversed."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=salt.encode(), n=2**14, r=8, p=1)
    return f"{salt}${digest.hex()}"


NO_USER_HASH = hash_password("nobody")


def password_matches(password, stored):
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def find_user(session: str | None = Cookie(default=None)):
    """The signed-in user, or None."""
    if not session:
        return None
    with reading() as db:
        return db.execute(
            "SELECT users.* FROM users JOIN sessions ON sessions.user_id = users.id"
            " WHERE token_hash = %s AND expires_at > %s",
            (hash_token(session), time.time()),
        ).fetchone()


def require_user(user=Depends(find_user)):
    if not user:
        raise HTTPException(401, "Please sign in first.")
    return user


def start_session(db, user_id, response):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at < %s", (time.time(),))
    db.execute("INSERT INTO sessions VALUES (%s, %s, %s)", (hash_token(token), user_id, time.time() + SESSION_SECONDS))
    response.set_cookie(
        "session",
        token,
        max_age=SESSION_SECONDS,
        httponly=True,  # JavaScript can't read it
        samesite="lax",  # other websites can't use it to send changes
        secure=get_setting("SITE_URL", "").startswith("https"),
    )


class Login(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)

    @field_validator("email")
    @classmethod
    def tidy_email(cls, value):
        return value.strip().lower()


@router.post("/signup")
def sign_up(form: Login, request: Request, response: Response):
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", form.email):
        raise HTTPException(400, "Enter a valid email address.")
    if len(form.password) < 8:
        raise HTTPException(400, "Use at least 8 characters for the password.")
    limits.limit_sign_up(limits.visitor_address(request))
    password_hash = hash_password(form.password)  # slow on purpose, so before we take a connection
    try:
        with database() as db:
            user = db.execute(
                "INSERT INTO users (email, password_hash, settings) VALUES (%s, %s, %s) RETURNING id",
                (form.email, password_hash, json.dumps(DEFAULT_SETTINGS)),
            ).fetchone()
            start_session(db, user["id"], response)
    except UniqueViolation:
        raise HTTPException(409, "This email already has an account. Sign in instead.")
    return {}


@router.post("/login")
def log_in(form: Login, request: Request, response: Response):
    limits.limit_sign_in(limits.visitor_address(request), form.email)
    with reading() as db:
        user = db.execute("SELECT * FROM users WHERE email = %s", (form.email,)).fetchone()
    # Do the same work for unknown emails, so timing doesn't reveal who has an account.
    if not password_matches(form.password, user["password_hash"] if user else NO_USER_HASH) or not user:
        raise HTTPException(400, "The email or password is wrong.")
    with database() as db:
        start_session(db, user["id"], response)
    return {}


@router.post("/logout")
def log_out(response: Response, session: str | None = Cookie(default=None)):
    if session:
        with database() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_token(session),))
    response.delete_cookie("session")
    return {}


import limits  # noqa: E402  (at the end, because limits.py needs find_user from this file)
