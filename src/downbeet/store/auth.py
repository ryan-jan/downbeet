"""Local accounts, browser sessions and API tokens.

Passwords are hashed with argon2id. Session and API tokens are random and only their SHA-256
hashes are stored, so a copy of the database can't be used to sign in.
"""

import hashlib
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import BaseModel

from downbeet.store.db import Database
from downbeet.store.mappings import utc_timestamp

MIN_PASSWORD_LENGTH = 10
# Tokens start with this, so they're easy to recognise in a config file or a leak scanner.
TOKEN_PREFIX = "dbt_"  # noqa: S105

_hasher = PasswordHasher()
# Checked against when a username doesn't exist, so a login takes as long either way.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


class User(BaseModel):
    id: int
    username: str
    created_at: datetime


class ApiToken(BaseModel):
    id: int
    name: str
    prefix: str
    username: str
    created_at: datetime
    last_used_at: datetime | None = None


class AuthError(Exception):
    """A refusal with a message fit to show a user."""


class SetupDone(AuthError):
    def __init__(self) -> None:
        super().__init__("Downbeet already has an account. Sign in instead.")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"passwords need at least {MIN_PASSWORD_LENGTH} characters")
    return password


def _check_username(username: str) -> str:
    name = username.strip()
    if not name or len(name) > 64 or any(c.isspace() for c in name):
        raise AuthError("usernames are 1 to 64 characters, with no spaces")
    return name


def _user(row: sqlite3.Row) -> User:
    return User.model_validate({k: row[k] for k in ("id", "username", "created_at")})


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


class AuthRepository:
    def __init__(self, db: Database):
        self._db = db

    # Users

    def has_users(self) -> bool:
        with self._db.read() as conn:
            return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def users(self) -> list[User]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
        return [_user(r) for r in rows]

    def add_user(self, username: str, password: str, *, first: bool = False) -> User:
        """Add an account. With `first`, only while there are none, which is first-run setup."""
        name = _check_username(username)
        password_hash = _hasher.hash(check_password(password))
        with self._db.write() as conn:
            # Checked inside the write transaction, so two first visitors can't both win.
            if first and conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise SetupDone()
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
                raise AuthError(f"there's already an account called {name}")
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                (name, password_hash, utc_timestamp()),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _user(row)

    def delete_user(self, user_id: int, *, acting: User) -> None:
        if user_id == acting.id:
            raise AuthError("you can't delete your own account")
        with self._db.write() as conn:
            if conn.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount == 0:
                raise AuthError(f"no account {user_id}")

    def verify(self, username: str, password: str) -> User | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        try:
            _hasher.verify(row["password_hash"] if row else _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            return None
        if row is None:
            return None
        if _hasher.check_needs_rehash(row["password_hash"]):
            self._set_hash(row["id"], _hasher.hash(password))
        return _user(row)

    def change_password(self, user: User, current: str, new: str) -> None:
        if self.verify(user.username, current) is None:
            raise AuthError("the current password is wrong")
        self._set_hash(user.id, _hasher.hash(check_password(new)))
        # Other browsers signed in as this user have to sign in again.
        with self._db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user.id,))

    def _set_hash(self, user_id: int, password_hash: str) -> None:
        with self._db.write() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id)
            )

    # Sessions

    def start_session(self, user: User, lifetime: timedelta) -> str:
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self._db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (utc_timestamp(),))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    _hash_token(token),
                    user.id,
                    utc_timestamp(),
                    (now + lifetime).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                ),
            )
        return token

    def session_user(self, token: str) -> User | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT u.*, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token_hash = ?",
                (_hash_token(token),),
            ).fetchone()
        if row is None or _parse(row["expires_at"]) < datetime.now(UTC):
            return None
        return _user(row)

    def end_session(self, token: str) -> None:
        with self._db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))

    # API tokens

    def create_token(self, user: User, name: str) -> tuple[ApiToken, str]:
        """A new token. Its value is only ever returned here."""
        label = name.strip()
        if not label or len(label) > 100:
            raise AuthError("give the token a name of up to 100 characters")
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self._db.write() as conn:
            cursor = conn.execute(
                "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    user.id,
                    label,
                    _hash_token(token),
                    token[: len(TOKEN_PREFIX) + 4],
                    utc_timestamp(),
                ),
            )
            token_id = cursor.lastrowid
        if token_id is None:
            raise AuthError("the token wasn't saved")
        return self._token(token_id), token

    def _token(self, token_id: int) -> ApiToken:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT t.*, u.username FROM api_tokens t JOIN users u ON u.id = t.user_id"
                " WHERE t.id = ?",
                (token_id,),
            ).fetchone()
        return ApiToken.model_validate(dict(row))

    def tokens(self) -> list[ApiToken]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT t.*, u.username FROM api_tokens t JOIN users u ON u.id = t.user_id"
                " ORDER BY t.created_at"
            ).fetchall()
        return [ApiToken.model_validate(dict(r)) for r in rows]

    def delete_token(self, token_id: int) -> None:
        with self._db.write() as conn:
            if conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,)).rowcount == 0:
                raise AuthError(f"no token {token_id}")

    def token_user(self, token: str) -> User | None:
        hashed = _hash_token(token)
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT u.*, t.id AS token_id, t.last_used_at FROM api_tokens t"
                " JOIN users u ON u.id = t.user_id WHERE t.token_hash = ?",
                (hashed,),
            ).fetchone()
        if row is None:
            return None
        # Recorded at most once a minute, so a busy script doesn't write on every request.
        last = row["last_used_at"]
        if last is None or _parse(last) < datetime.now(UTC) - timedelta(minutes=1):
            with self._db.write() as conn:
                conn.execute(
                    "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                    (utc_timestamp(), row["token_id"]),
                )
        return _user(row)
