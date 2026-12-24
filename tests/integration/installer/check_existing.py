"""Simulate another owner's installation with a real, disposable local Syncthing."""

import json
import secrets
import subprocess
import sys
import xml.etree.ElementTree as ET
from copy import deepcopy


def add_test_folder(path, device, peer):
    config = path / "config.xml"
    doc = ET.parse(config)
    root = doc.getroot()
    other = ET.SubElement(root, "device", id=peer, name="offline-peer")
    ET.SubElement(other, "address").text = "tcp://127.0.0.1:1"
    ET.SubElement(other, "paused").text = "true"
    folder = deepcopy(root.find("defaults/folder"))
    directory = path / "test-folder"
    directory.mkdir()
    folder.attrib.update(id="fixture", label="SCC fixture", path=str(directory))
    for member in folder.findall("device"):
        folder.remove(member)
    for member in (device, peer):
        ET.SubElement(folder, "device", id=member)
    root.append(folder)
    doc.write(config, encoding="utf-8")


def check_existing(package, work, run, wait_for):
    sys.path[:0] = [str(package), str(package / "library")]
    import local_syncthing as st

    profile = work / "existing"
    standard = profile / "Syncthing"
    legacy = profile / ".config/syncthing"
    legacy.parent.mkdir(parents=True)
    binary = st.verified_binary(package)
    st.initialize(binary, standard, True)
    st.initialize(binary, legacy, True)
    for path in (standard, legacy):
        (path / "scc-owned").unlink()
    source = st.connection(binary, standard, None)
    peer = st.connection(binary, legacy, None)
    add_test_folder(standard, source.expected_device_id, peer.expected_device_id)
    config = standard / "config.xml"
    other = (legacy / "config.xml").read_bytes()
    stopped = config.read_bytes()

    # An existing profile with a missing key must not be re-initialized.
    broken = profile / "local-sync"
    broken.mkdir()
    (broken / "scc-owned").write_bytes(b"1")
    (broken / "config.xml").write_bytes(b"preserve")
    denied = ET.parse(legacy / "config.xml")
    denied.find("gui/address").text = "0.0.0.0:8384"
    denied.write(legacy / "config.xml", encoding="utf-8")
    unsupported = (legacy / "config.xml").read_bytes()
    with run(package, profile) as (client, proc):
        client.change("center")
        wait_for(lambda: client.stage("source"), proc)
        choices = json.loads(client.call())["syncthing"]["choices"]
        assert choices == ["standard", "legacy", "managed", "skip"]
        for choice, error in (("managed", "profile"), ("legacy", "unsupported")):
            client.change("source/" + choice)
            wait_for(lambda: client.stage("source"), proc)
            assert json.loads(client.call())["syncthing"]["problem"] == error
        assert (broken / "config.xml").read_bytes() == b"preserve"
        assert not (broken / "key.pem").exists()
        assert (legacy / "config.xml").read_bytes() == unsupported
        client.change("source/standard")
        wait_for(lambda: client.stage("source"), proc)
        assert json.loads(client.call())["syncthing"]["problem"] in ("timeout", "unreachable")
        assert not (profile / "local-source.json").exists()
        assert config.read_bytes() == stopped
    (legacy / "config.xml").write_bytes(other)

    service = subprocess.Popen(
        [binary, "serve", "--home", standard, "--no-browser", "--no-upgrade", "--no-restart"],
        **st.native(worker=True),
    )
    try:

        def ready():
            try:
                st.check_service(source)
                return True
            except st.AdapterError:
                return False

        wait_for(ready, service)
        before = config.read_bytes()
        key = source.api_key.get_secret_value().encode()
        owner = {"login": "admin", "password": secrets.token_urlsafe(27)}
        for attempt in range(2):
            with run(package, profile) as (client, proc):
                if not attempt:
                    wait_for(lambda: client.stage("source"), proc)
                    client.change("source/standard")
                    wait_for(lambda: client.stage("owner"), proc)
                    client.call("owner", body=owner)
                wait_for(lambda: client.stage("ready"), proc)
                client.call("/api/auth/login", body=owner)
                data = client.call("/api/nodes")
                assert key not in data and key not in client.call()
                nodes = json.loads(data)
                assert nodes["total"] == 1
                node = nodes["items"][0]
                assert node["syncthing_device_id"] == source.expected_device_id
                folders = client.call(f"/api/nodes/{node['id']}/folders")
                assert key not in folders
                assert json.loads(folders)["items"][0]["syncthing_folder_id"] == "fixture"
            assert service.poll() is None
            assert key not in (profile / "local-source.json").read_bytes()
            assert key not in (profile / "postgres.log").read_bytes()
            assert config.read_bytes() == before
            assert (legacy / "config.xml").read_bytes() == other
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)

    # Replacing a profile cannot silently bind a different identity, even after restart.
    standard.rename(profile / "original")
    legacy.rename(standard)
    with run(package, profile) as (client, proc):
        wait_for(lambda: client.stage("source"), proc)
        sync = json.loads(client.call())["syncthing"]
        assert sync["problem"] == "identity_mismatch"
        assert sync["choices"] == ["resume", "skip"]
        client.change("source/skip")
        wait_for(lambda: client.stage("ready"), proc)
        assert not json.loads(client.call())["syncthing"]["capabilities"]
        assert (standard / "config.xml").read_bytes() == other
    with run(package, profile) as (client, proc):
        wait_for(lambda: client.stage("source"), proc)
        assert json.loads(client.call())["syncthing"]["problem"] == "identity_mismatch"
        assert (standard / "config.xml").read_bytes() == other
    print("Existing and stopped profiles, identity, folder, permissions and isolation OK")
