"""Passwords, revocable short-lived bearer credentials and role checks."""

import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from database import Problem, User
from schemas import Token

PASSWORDS = PasswordHasher()
BEARER = HTTPBearer(
    auto_error=False, bearerFormat="JWT", description="Получите access_token в POST /auth/token"
)
ROLES = ("viewer", "researcher", "admin")
TTL = 3600


def set_user(database, username, password, role, *, create_only=False):
    if not username.strip() or len(username) > 80 or role not in ROLES or not 12 <= len(password) <= 256:
        raise ValueError("Нужны логин до 80 символов, допустимая роль и пароль от 12 до 256 символов")
    hashed = PASSWORDS.hash(password)
    with database.session() as db:
        user = db.scalar(select(User).where(User.username == username))
        if not user:
            db.add(User(username=username, password_hash=hashed, role=role))
        elif not create_only:
            user.role, user.password_hash = role, hashed
            user.revision += 1


class Auth:
    def __init__(self, database, secret):
        if len(secret.encode()) < 32:
            raise RuntimeError("JWT_SECRET должен содержать не менее 32 байт")
        self.secret = secret
        self.db = database.session
        self.fallback = PASSWORDS.hash(secrets.token_hex(24))
        self.attempts = defaultdict(deque)
        self.lock = threading.Lock()

    def login(self, data, address):
        with self.lock:
            now = time.monotonic()
            attempts = self.attempts[address]
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 10:
                raise Problem("Слишком много попыток. Попробуйте через минуту", 429)
            attempts.append(now)
        with self.db(False) as db:
            user = db.scalar(select(User).where(User.username == data.username))
        try:
            PASSWORDS.verify(user.password_hash if user else self.fallback, data.password.get_secret_value())
        except VerificationError:
            raise Problem("Неверный логин или пароль", 401) from None
        if not user or not user.enabled:
            raise Problem("Неверный логин или пароль", 401)
        now = int(time.time())
        payload = {
            "sub": str(user.id),
            "rev": user.revision,
            "iss": "sre-research",
            "aud": "studio",
            "exp": now + TTL,
            "iat": now,
            "jti": secrets.token_hex(16),
        }
        return Token(
            access_token=jwt.encode(payload, self.secret, algorithm="HS256"),
            role=user.role,
            user_id=user.id,
            expires_in=TTL,
        )

    def verify(self, token):
        try:
            data = jwt.decode(
                token,
                self.secret,
                algorithms=["HS256"],
                audience="studio",
                issuer="sre-research",
                options={"require": ["sub", "rev", "exp", "iat", "jti"]},
            )
            user_id = int(data["sub"])
        except (jwt.PyJWTError, ValueError, TypeError):
            raise Problem("Требуется действующий JWT", 401) from None
        with self.db(False) as db:
            user = db.get(User, user_id)
            if not user or not user.enabled or user.revision != data["rev"] or user.role not in ROLES:
                raise Problem("Доступ отозван", 401)
            return user


def require(role):
    def authorized(
        request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)]
    ):
        if not credentials:
            raise Problem("Сначала войдите в систему", 401)
        user = request.app.state.auth.verify(credentials.credentials)
        if ROLES.index(user.role) < ROLES.index(role):
            raise Problem("Недостаточно прав", 403)
        return user

    return Depends(authorized)
