"""Authentication without framework objects or Syncthing calls."""

from threading import Lock
from time import monotonic_ns
from uuid import UUID

from app.config import Settings
from app.contracts.dto import Session, User
from app.contracts.errors import AppError
from app.contracts.interfaces import Clock
from app.db import DatabaseNotReady
from app.registry.admin import AdminRecord, AdminStore
from app.registry.security import (
    InvalidSession,
    LoginLimiter,
    PasswordHasher,
    PasswordHashError,
    SessionClaims,
    SessionCodec,
)


class LocalObserverSessions:
    """The installed centre has one process and a fresh cookie secret at each start."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.closed: dict[UUID, int] = {}
        self.sessions: dict[str, SessionClaims] = {}

    def add(self, claims: SessionClaims, started: int, now) -> bool:
        with self.lock:
            if started <= self.closed.get(claims.user_id, -1):
                return False
            self.sessions = {
                key: item for key, item in self.sessions.items() if item.expires_at > now
            }
            self.sessions[claims.csrf_token] = claims
            return True

    def accepts(self, claims: SessionClaims) -> bool:
        with self.lock:
            return self.sessions.get(claims.csrf_token) == claims

    def close(self, user_id: UUID) -> None:
        with self.lock:
            self.closed[user_id] = monotonic_ns()
            self.sessions = {
                key: item for key, item in self.sessions.items() if item.user_id != user_id
            }


class AdministratorAuth:
    def __init__(
        self,
        settings: Settings,
        store: AdminStore,
        clock: Clock,
        *,
        hasher: PasswordHasher | None = None,
        limiter: LoginLimiter | None = None,
        operators_enabled: bool = False,
    ) -> None:
        self.settings, self.store, self.clock = settings, store, clock
        self.hasher = hasher if hasher is not None else PasswordHasher()
        self.limiter = limiter if limiter is not None else LoginLimiter()
        self.operators_enabled = operators_enabled
        self.local_sessions: LocalObserverSessions | None = None
        self._dummy = self.hasher.dummy_hash()

    def _codec(self) -> SessionCodec:
        if self.settings.session_secret is None:
            raise AppError(
                503, "auth_not_configured", "Administrator authentication is not configured"
            )
        return SessionCodec(self.settings.session_secret.get_secret_value())

    def _lookup(self, *, login=None, user_id=None) -> AdminRecord | None:
        try:
            if self.operators_enabled:
                account = (
                    self.store.by_login(login) if login is not None else self.store.by_id(user_id)
                )
                configured = account is not None or self.store.administrator() is not None
            else:
                admin = self.store.administrator()
                configured = admin is not None
                account = admin if configured and (login is None or admin.login == login) else None
        except DatabaseNotReady:
            raise AppError(503, "service_unavailable", "Database is unavailable") from None
        if not configured:
            raise AppError(
                503, "auth_not_configured", "Administrator authentication is not configured"
            )
        return account

    def _active(self, account: AdminRecord) -> bool:
        return account.is_active and (account.role == "administrator" or self.operators_enabled)

    @staticmethod
    def _session(admin: AdminRecord, claims) -> Session:
        return Session(
            user=User(id=admin.id, login=admin.login, role=admin.role),
            csrf_token=claims.csrf_token,
            expires_at=claims.expires_at,
        )

    def login(self, login: str, password: str, peer: str) -> tuple[str, Session]:
        codec = self._codec()
        started = monotonic_ns()
        with self.limiter.reserve(peer):
            admin = self._lookup(login=login.lower())
            try:
                encoded = admin.password_hash if admin is not None else self._dummy
                if admin is not None:
                    self.hasher.validate(encoded)
                valid = self.hasher.verify(password, encoded)
            except (PasswordHashError, MemoryError, ValueError):
                raise AppError(
                    503, "auth_not_configured", "Administrator authentication is unavailable"
                ) from None
            if admin is None or not valid or not self._active(admin):
                raise AppError(401, "invalid_credentials", "Invalid administrator credentials")
            try:
                recorded = self.store.mark_login(admin, self.clock.now_utc())
            except DatabaseNotReady:
                raise AppError(503, "service_unavailable", "Database is unavailable") from None
            if not recorded:
                raise AppError(401, "invalid_credentials", "Invalid administrator credentials")
            token, claims = codec.issue(admin.id, self.clock.now_utc())
            if (
                admin.role == "operator"
                and self.local_sessions is not None
                and not self.local_sessions.add(claims, started, self.clock.now_utc())
            ):
                raise AppError(401, "invalid_credentials", "Invalid administrator credentials")
            return token, self._session(admin, claims)

    def authenticate(self, token: str | None) -> Session:
        codec = self._codec()
        # Preserve the A2 distinction between an uninitialized service and a missing cookie.
        admin = self._lookup() if not self.operators_enabled else None
        try:
            claims = codec.read(token, self.clock.now_utc())
        except InvalidSession:
            raise AppError(
                401, "authentication_required", "Administrator session is required"
            ) from None
        if self.operators_enabled:
            admin = self._lookup(user_id=claims.user_id)
        if (
            admin is None
            or admin.id != claims.user_id
            or not self._active(admin)
            or (
                admin.role == "operator"
                and self.local_sessions is not None
                and not self.local_sessions.accepts(claims)
            )
        ):
            raise AppError(401, "authentication_required", "Administrator session is required")
        return self._session(admin, claims)
