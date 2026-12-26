from uuid import uuid4

import pytest
from app.agents.inventory_protocol import InventoryReport
from pydantic import ValidationError

FILE = {"filename": "example.txt", "size": 5, "sha256": "f" * 64}


@pytest.mark.parametrize(
    "report",
    [
        {"files": [FILE | {"data": "hello"}]},
        {"files": [FILE | {"filename": "../secret.txt"}]},
        {"files": [FILE | {"filename": "C:\\folder\\file.txt"}]},
        {"files": [FILE | {"size": True}]},
        {"files": [FILE, FILE]},
        {"status": "unavailable", "files": [FILE]},
        {"pending": ["open.txt"]},
        {"status": "settling", "pending": ["example.txt"], "files": [FILE]},
        {"observed_at": "2000-01-01T00:00:00Z"},
    ],
)
def test_no_paths_bytes_time_or_ambiguous_names(report):
    with pytest.raises(ValidationError):
        InventoryReport.model_validate(
            {"folder_uuid": uuid4(), "request_id": uuid4(), "status": "complete"} | report
        )
