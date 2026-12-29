"""Transfer ownership through two local wizards. Never use an existing profile."""

import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "recovery"))
from lab import browser, connect, external, launch, run, seed, snapshot, temporary, wait_for  # noqa: E402


def send(client, data, expected):
    request = Request(
        client.origin + "/setup/transfer/receive",
        data=data,
        headers={"Origin": client.origin, "X-SCC-Setup": client.key, "X-SCC-Receive": "confirm"},
    )
    try:
        result = client.http.open(request, timeout=15)
    except HTTPError as exc:
        result = exc
    with result:
        assert result.status == expected


def check(package, work, interrupt):
    source, dest = work / "source", work / "target"
    file = work / "sealed.sccmove"
    with external(package, source):
        owner, rows = seed(package, source, backup=False)
        with run(package, source) as (old, proc):
            wait_for(lambda: old.stage("ready"), proc)
            with connect(source) as db:
                db.execute(
                    "insert into file_uploads(folder_id,id,owner_id,filename,temporary_name,"
                    "size,sha256,binding,data,updated_at) select f.id,'1234567890abcdef',"
                    "u.id,'demo.txt','temp',4,repeat('0',64),repeat('1',64),'demo',now() "
                    "from folders f cross join app_users u where u.role='administrator'"
                )
                db.execute(
                    "insert into device_agents(id,node_id,device_id,display_name,folders,"
                    "invitation_digest,credential_digest,created_at,expires_at,confirmed_at) "
                    "select gen_random_uuid(),id,syncthing_device_id,'lab','[]',repeat('1',64),"
                    "repeat('2',64),now(),now()+interval '1 hour',now() from managed_nodes"
                )
                db.execute(
                    "insert into device_agent_commands(agent_id,command_id,folder_id,paused,status,"
                    "created_at,expires_at) select id,gen_random_uuid(),'demo',true,'pending',"
                    "now(),now()+interval '1 hour' from device_agents"
                )
                db.execute(
                    "insert into direct_folders(folder_id,revision,device_only,members) "
                    "select id,7,false,'[]' from folders"
                )
            old.call("transfer/send", body={}, expected=401)
            new, child = launch(package, dest)
            try:
                browser(
                    HERE / "handover.cjs",
                    source,
                    dict(owner=owner, target=str(dest / "session"), file=str(file)),
                )
                assert old.stage("retired") and not (source / "database/postmaster.pid").exists()
                old.call("retry", body={}, expected=409)
                if interrupt:
                    wait_for(lambda: (dest / "incoming.sccmove").exists(), child)
                    child.kill()
                    child.wait(10)
                    new, child = launch(package, dest)

                def confirmed():
                    state = json.loads(new.call())
                    if state["stage"] == "failed":
                        raise RuntimeError(state["operation"])
                    return state["operation"] == "received"

                wait_for(confirmed, child)
                assert new.stage("ready") and snapshot(dest) == rows
                assert not (dest / "recipient.key").exists()
                assert not (dest / "local-source.json").exists()
                assert not (dest / "Syncthing").exists()
                new.call("/api/auth/me", expected=401)
                new.call("/api/auth/login", body=owner)
                with connect(dest) as db:
                    assert db.execute("select count(*) from file_uploads").fetchone() == (0,)
                    assert db.execute(
                        "select revoked_at is not null from device_agents"
                    ).fetchall() == [(True,)]
                    assert db.execute("select status from device_agent_commands").fetchall() == [
                        ("revoked",)
                    ]
                    assert db.execute(
                        "select revision,device_only from direct_folders"
                    ).fetchall() == [(7, False)]
                    assert db.execute("select connection_ref from managed_nodes").fetchall() == [
                        (None,)
                    ]
                send(new, file.read_bytes(), 409)
            finally:
                if child.poll() is None:
                    new.change("stop")
                    child.wait(45)
        with run(package, source) as (old, proc), run(package, dest) as (new, child):
            assert old.stage("retired")
            old.call("/health/ready", expected=503)
            old.call("center", body={}, expected=409)
            assert old.call("transfer/download", body={}) == file.read_bytes()
            assert not (source / "database/postmaster.pid").exists()
            wait_for(lambda: new.stage("ready"), child)
            assert snapshot(dest) == rows
            new.change("reconnect")
            wait_for(lambda: new.stage("source"), child)
            new.change("source/managed")
            wait_for(lambda: new.stage("ready"), child)
            with connect(dest) as db:
                assert db.execute("select count(*) from managed_nodes").fetchone() == (2,)
                assert db.execute("select count(*) from folder_grants").fetchone() == (
                    len(rows[2]),
                )
                assert db.execute(
                    "select count(*) from folder_grants g join folders f on g.folder_id=f.id "
                    "join managed_nodes n on f.node_id=n.id where n.connection_ref='scc-local'"
                ).fetchone() == (0,)
        with run(package, work / "unrelated") as (other, third):
            other.call("transfer/code", body={})
            send(other, file.read_bytes(), 202)
            wait_for(lambda: json.loads(other.call())["operation"] == "invalid_transfer", third)
            assert not (work / "unrelated/database").exists()
    print(
        "Transfer, corruption, replay, restart, singleton, permissions, history, exclusion OK",
        "interrupted" if interrupt else "normal",
    )


if __name__ == "__main__":
    for failure in (False, True):
        start = time.monotonic()
        with temporary() as directory:
            check(Path(sys.argv[1]).resolve(), directory, failure)
        print(round(time.monotonic() - start, 2), "seconds", flush=True)
