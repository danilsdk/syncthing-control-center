"""On the private stopped fixture only, restore the pre-A35 default for new operators."""

import sys
import tempfile
from pathlib import Path

kit, home = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
assert home.name == "center" and home.parent.name.startswith("scc-consent-observers-")
assert home.parent.parent == Path(tempfile.gettempdir()).resolve()
assert not (home / "database/postmaster.pid").exists() and not (home / "session").exists()
sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]

from app.models import AppUser  # noqa: E402
from local_stack import Cluster, migrate  # noqa: E402
from sqlalchemy import select  # noqa: E402

cluster = Cluster(home)
try:
    db = migrate(cluster.start("http://127.0.0.1:8000"))
    try:
        with db.session() as session:
            user = session.scalar(
                select(AppUser).where(AppUser.login == "prepared", AppUser.role == "operator")
            )
            assert user and not user.is_active
            user.is_active = True
            session.commit()
    finally:
        db.close()
finally:
    cluster.stop()
