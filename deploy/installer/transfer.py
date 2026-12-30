"""One-way, recipient-bound handover. Never start a worker when exporting or importing."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets

from maintenance import check, present
from recovery import confirm_ready

DOMAIN = b"SCC handover 1"
LIMIT = 256 * 1024**2
# These contain file bodies, one-time grants or volatile inventories.
OMIT = {"file_uploads", "direct_transfers", "device_inventories"}


def encode_key(key):
    raw = key + hashlib.sha256(DOMAIN + key).digest()[:4]
    return base64.b32encode(raw).decode()


def decode_key(code):
    compact = "".join(code.upper().split()).replace("-", "")
    if not re.fullmatch("[A-Z2-7]{32}", compact):
        raise ValueError("Invalid handover code")
    key = base64.b32decode(compact)[:16]
    if not hmac.compare_digest(encode_key(key), compact):
        raise ValueError("Check code")
    return key


def clean(home):
    return not any(
        present(home / name)
        for name in (
            "role",
            "database",
            "database.key",
            "center-backups",
            "outgoing.sccmove",
            "incoming.sccmove",
            "received",
            "recovery.json",
            "local-source.json",
            "local-sync",
            "lan-device.json",
            "lan-enabled",
            "center-control.json",
            "pause-permissions.json",
            "lan-identity.pem",
            "center-without-source",
            "agent",
            "lan-port",
            "desktop-alerts.json",
            "update.json",
        )
    )


def receive_code(state):
    if not clean(state.home):
        raise ValueError("Not a clean profile")
    path = state.home / "recipient.key"
    if not present(path):
        state.write(path, secrets.token_bytes(16))
    if check(path).st_size != 16:
        raise ValueError
    return encode_key(path.read_bytes())


def tables():
    from app.models import Base

    # Only local metadata supplies identifiers. No SQL or filesystem paths from the sender.
    return {
        t.name: ", ".join(f'"{c.name}"' for c in t.columns)
        for t in Base.metadata.sorted_tables
        if t.name not in OMIT
    }


def schema(cursor):
    cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
    return [row[0] for row in cursor.fetchall()]


def dump(db):
    from app.registry.admin import AdminStore

    owner = AdminStore(db).administrator()
    if not owner or not owner.is_active:
        raise ValueError("No active owner")
    with db.engine.connect() as conn, conn.connection.driver_connection.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        manifest = dict(schema=schema(cur), owner=str(owner.id), tables={})
        remaining = LIMIT - 1024**2
        for table, columns in tables().items():
            data = bytearray()
            with cur.copy(f'COPY "{table}" ({columns}) TO STDOUT') as source:
                for chunk in source:
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("Transfer too large")
                    data.extend(chunk)
            manifest["tables"][table] = data.decode("utf8")
        raw = json.dumps(manifest, ensure_ascii=False).encode()
        if len(raw) + 32 > LIMIT:
            raise ValueError("Transfer too large")
        return raw


def load(db, packet):
    from app.registry.admin import AdminStore

    # PostgreSQL applies all tables and revocations in one transaction. If a
    # restart finds the owner, this transaction was already committed.
    with db.engine.begin() as conn, conn.connection.driver_connection.cursor() as cur:
        names = tables()
        if packet["schema"] != schema(cur) or names.keys() != packet["tables"].keys():
            raise ValueError("Unexpected schema")
        cur.execute("SELECT id FROM app_users WHERE role = 'administrator'")
        if cur.fetchone() is None:
            for table, columns in names.items():
                with cur.copy(f'COPY "{table}" ({columns}) FROM STDIN') as dest:
                    dest.write(packet["tables"][table].encode())
            cur.execute("UPDATE device_agents SET revoked_at=now() WHERE revoked_at IS NULL")
            cur.execute(
                "UPDATE device_agent_commands SET status='revoked', finished_at=now() "
                "WHERE status IN ('pending','started')"
            )
            cur.execute(
                "UPDATE managed_nodes SET api_status='unknown', last_checked_at=NULL, "
                "last_seen_at=NULL, source_start_time_raw=NULL, source_session_id=NULL, "
                "source_stream_anchor=NULL, last_event_id=0"
            )
            # The next local Syncthing has a distinct identity and no inherited grants.
            cur.execute(
                "UPDATE managed_nodes SET connection_ref=NULL, display_name='Прежний компьютер' "
                "WHERE connection_ref='scc-local'"
            )
            cur.execute(
                "UPDATE folders SET actual_paused=NULL, config_observed_at=NULL, "
                "runtime_state=NULL, runtime_observed_at=NULL, topology_mode=NULL, "
                "topology_observed_at=NULL, topology_device_ids=NULL"
            )
            # Leave direct_folders and their revision untouched. Unreachable
            # server copies are not proof of detachment.
        cur.execute("SELECT id FROM app_users WHERE role='administrator' AND is_active")
        if [str(row[0]) for row in cur.fetchall()] != [packet["owner"]]:
            raise ValueError("Wrong owner")
    if str(AdminStore(db).administrator().id) != packet["owner"]:
        raise ValueError("Owner missing")


def decrypt(home, data):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    path = home / "recipient.key"
    check(path)
    raw = AESGCM(path.read_bytes()).decrypt(data[:12], data[12:], DOMAIN)
    return json.loads(raw)


def retire(state):
    if present(state.home / "database/postmaster.pid"):
        raise ValueError("Stop unconfirmed")
    check(state.home / "outgoing.sccmove")
    if state.role != "retired":
        state.write(state.role_file, b"retired")
    state.role, state.stage, state.operation = "retired", "retired", None


def export_center(state, key):
    from app.db import Database
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    target = state.home / "outgoing.sccmove"
    try:
        state.close()
        if state.worker or state.alerts or state.cluster.owned or present(target):
            raise ValueError("Stop unconfirmed")
        try:
            db = Database(state.cluster.start(state.origin))
            try:
                payload = dump(db)
            finally:
                db.close()
        finally:
            state.cluster.stop()
        if present(state.home / "database/postmaster.pid"):
            raise ValueError("Stop unconfirmed")
        nonce = secrets.token_bytes(12)
        sealed = nonce + AESGCM(key).encrypt(nonce, payload, DOMAIN)
        # Existence of this atomic file is itself a permanent interlock. No
        # download is enabled before retirement of the old role is durable.
        state.write(target, sealed)
        retire(state)
    except Exception:
        state.stage, state.operation = "failed", "send_failed"


def import_center(state, data=None):
    from local_stack import migrate

    home = state.home
    incoming = home / "incoming.sccmove"
    try:
        if data is not None:
            if not clean(home):
                raise ValueError
            decrypt(home, data)
            state.write(incoming, data)
        if state.role != "center":
            check(incoming)
            packet = decrypt(home, incoming.read_bytes())
            state.write(state.role_file, b"receiving")
            state.role = "receiving"
            try:
                db = migrate(state.cluster.start(state.origin))
                try:
                    load(db, packet)
                finally:
                    db.close()
            finally:
                state.cluster.stop()
            state.write(home / "center-without-source", b"1")
            state.write(home / "received", hashlib.sha256(incoming.read_bytes()).digest())
            state.write(state.role_file, b"center")
            state.role = "center"
        (home / "recipient.key").unlink(missing_ok=True)
        state.start_center("skip", restoring=True)
        confirm_ready(state)
        state.maintenance.ready()
        incoming.unlink()
        state.operation = "received"
    except Exception:
        state.close()
        if not present(incoming) and not state.role:
            state.stage, state.operation = "choose", "invalid_transfer"
        else:
            state.stage, state.operation = "failed", "receive_failed"


def begin(state, job, *args):
    state.stage, state.operation, state.failure = "transferring", "transferring", None
    state.task = asyncio.create_task(asyncio.to_thread(job, state, *args))


def resume(state):
    if present(state.home / "outgoing.sccmove") or state.role == "retired":
        try:
            retire(state)
        except Exception:
            state.stage, state.operation = "failed", "send_failed"
        return True
    if present(state.home / "incoming.sccmove") or state.role == "receiving":
        begin(state, import_center)
        return True
    return False
