"""Force the packaged registry to read Syncthing without relying on the worker cache."""

import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

kit, home = map(Path, sys.argv[1:])
assert home.parent.parent == Path(tempfile.gettempdir()).resolve()
assert home.parent.name.startswith("scc-consent-") and home.name == "registry"
home.mkdir(mode=0o777 if os.name == "nt" else 0o700)
sys.path.insert(0, str(kit))
import launcher  # noqa: E402
from app.models import ManagedNode  # noqa: E402
from sqlalchemy import select  # noqa: E402

state = launcher.Installation(home, "http://127.0.0.1:12345", isolated=True)
try:
    # Disable the observer only in this isolated test so it cannot hide a missing API adapter.
    with patch.object(launcher.LocalWorker, "start"):
        state.start_center("managed")
    assert state.stage == "owner"
    registry = state.api.state.registry
    with registry.database.session() as db:
        node = db.scalar(select(ManagedNode))
        node_id = node.id
        assert node.api_status == "ok"
    after_cache = datetime.now(UTC) + timedelta(
        seconds=registry.settings.observation_interval_seconds + 1
    )
    with patch.object(registry, "clock") as clock:
        clock.now_utc.return_value = after_cache
        assert registry.folders(node_id, 50, 0).total == 0
    with registry.database.session() as db:
        node = db.get(ManagedNode, node_id)
        assert node.last_checked_at >= after_cache and node.api_status == "ok"
    assert not state.source.settings.allow_commands
finally:
    state.close()
print("Registry after cache expiry without worker observation OK")
