"""Only disposable profiles, a real private external Syncthing and the kit's PostgreSQL."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "installer"))
from check_existing import add_test_folder  # noqa: E402
from check_package import Session, run, wait_for  # noqa: E402, F401


@contextmanager
def temporary(parent=None):
    if parent and shutil.disk_usage(parent).total > 2 * 1024**3:
        raise ValueError("Use only a dedicated disposable test volume <= 2 GiB")
    work = Path(tempfile.mkdtemp(dir=parent)).resolve()
    if os.name == "nt":
        # mkdtemp sets a restrictive ACL which may block the restricted initdb token.
        work.rmdir()
        work.mkdir()
    try:
        yield work
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("session")):
            shutil.rmtree(work)


@contextmanager
def limited(work):
    size, _, free = shutil.disk_usage(work)
    if size > 2 * 1024**3 or free < 100 * 1024**2:
        raise ValueError("Expected disposable small volume")
    with tempfile.TemporaryFile(dir=work) as file:
        while shutil.disk_usage(work).free > 48 * 1024**2:
            file.write(os.urandom(1024**2))
            file.flush()
        print("Free bytes on bounded volume:", shutil.disk_usage(work).free, flush=True)
        yield


@contextmanager
def external(package, home):
    sys.path[:0] = [str(package), str(package / "library"), str(package / "tls")]
    import local_syncthing as st

    home.mkdir()
    standard, peer = home / "Syncthing", home / "peer"
    binary = st.verified_binary(package)
    for folder in (standard, peer):
        st.initialize(binary, folder, True)
        (folder / "scc-owned").unlink()
    source = st.connection(binary, standard, None)
    add_test_folder(
        standard, source.expected_device_id, st.connection(binary, peer, None).expected_device_id
    )
    demo = standard / "test-folder/demo.txt"
    demo.write_bytes(secrets.token_bytes(128))
    with subprocess.Popen(
        [binary, "serve", "--home", standard, "--no-browser", "--no-upgrade", "--no-restart"],
        **st.native(worker=True),
    ) as process:
        try:

            def alive():
                try:
                    st.check_service(source)
                    return True
                except st.AdapterError:
                    return False

            wait_for(alive, process)
            keep = {
                f: f.read_bytes() for f in (demo, standard / "config.xml", standard / "key.pem")
            }
            yield source.expected_device_id
            assert process.poll() is None and alive()
            assert all(f.read_bytes() == value for f, value in keep.items())
        finally:
            process.terminate()
            process.wait(15)


def connect(home):
    import psycopg

    return psycopg.connect(
        host="127.0.0.1",
        port=int((home / "database/postmaster.pid").read_bytes().splitlines()[3]),
        dbname="postgres",
        user="scc",
        password=(home / "database.key").read_text(),
        connect_timeout=5,
    )


def snapshot(home):
    with connect(home) as db:
        assert db.execute(
            "select count(*) from pg_locks where locktype='advisory' and granted "
            "and classid=1935893248 and objid=1 and objsubid=2"
        ).fetchone() == (1,)
        rows = [
            db.execute("select " + fields + " from " + table + " order by 1").fetchall()
            for table, fields in [
                ("app_users", "id,login,role,is_active"),
                ("sync_rules", "*"),
                ("folder_grants", "*"),
                ("access_audit", "*"),
                ("folders", "id,node_id,syncthing_folder_id"),
            ]
        ]
        assert all(rows)
        return rows


def post(client, token, endpoint, data, status):
    request = Request(
        client.origin + endpoint,
        json.dumps(data).encode(),
        {
            "Origin": client.origin,
            "X-CSRF-Token": token,
            "Content-Type": "application/json",
            "X-SCC-Setup": client.key,
        },
    )
    with client.http.open(request, timeout=15) as result:
        assert result.status == status


def seed(package, home, *, backup=True):
    owner = dict(login="owner", password=secrets.token_urlsafe(27))
    with run(package, home) as (client, proc):
        client.change("center")
        wait_for(lambda: client.stage("source"), proc)
        client.change("source/standard")
        wait_for(lambda: client.stage("owner"), proc)
        client.call("owner", body=owner)
        token = json.loads(client.call("/api/auth/login", body=owner))["csrf_token"]
        post(
            client,
            token,
            "/api/access/operators",
            dict(login="observer", password=secrets.token_urlsafe(27)),
            201,
        )
        with connect(home) as db:
            db.execute(
                "insert into sync_rules(id, folder_id, days_mask, start_time, end_time, "
                "enabled) select gen_random_uuid(), id, 31, '09:00','13:00',false from folders"
            )
            db.execute(
                "insert into folder_grants select u.id,f.id,true,false,false,false "
                "from app_users u cross join folders f where u.login='observer'"
            )
        if backup:
            post(client, token, "/setup/maintenance/backup", {}, 202)
        return owner, snapshot(home)


def browser(script, home, data):
    subprocess.run(
        ["node", script, home / "session"], input=json.dumps(data).encode(), check=True, timeout=150
    )


def launch(package, home):
    python = package / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    (home / "session").unlink(missing_ok=True)
    proc = subprocess.Popen(
        [
            python,
            "-I",
            "-B",
            "-S",
            package / "launcher.py",
            "--background",
            "--isolated-profile",
            home,
        ]
    )

    def probe():
        client = Session(home / "session")
        client.call()
        return client

    return wait_for(probe, proc), proc
