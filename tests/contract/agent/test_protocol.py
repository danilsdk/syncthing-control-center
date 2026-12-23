import json
from pathlib import Path
from uuid import uuid4

import pytest
from app.agents.protocol import AgentClaim, AgentHeartbeat, AgentReceipt
from app.main import create_app
from pydantic import ValidationError

DEVICE = "-".join(["ABCDEFG"] * 8)


def test_device_protocol_has_its_own_authentication_and_admin_schema_is_in_sync():
    api = create_app().openapi()
    root = Path(__file__).resolve().parents[3]
    spec = json.loads((root / "docs/design/a/openapi.json").read_text(encoding="utf-8"))
    for path, methods in api["paths"].items():
        if path.startswith("/api/agents"):
            published = spec["paths"][path]
            assert methods.keys() == published.keys()
            for verb, operation in methods.items():
                documented = published[verb]
                assert operation.keys() == documented.keys()
                for key in operation.keys() - {"responses"}:
                    assert operation[key] == documented[key]
                assert operation["responses"].keys() == documented["responses"].keys()
                for code, response in operation["responses"].items():
                    expected = documented["responses"][code]
                    if "$ref" in expected:
                        expected = spec["components"]["responses"][expected["$ref"].split("/")[-1]]
                        assert response["content"] == expected["content"]
                    else:
                        assert response == expected
                assert operation["security"] == [{"adminSession": []}]
                if verb == "post":
                    assert {"Origin", "X-CSRF-Token"} <= {
                        param["name"] for param in operation["parameters"] if param["required"]
                    }
        elif path.startswith("/api/direct-files/"):
            assert methods == spec["paths"][path]
            assert all(op["security"] == [{"adminSession": []}] for op in methods.values())
        elif path.startswith("/api/agent/v1") and not path.endswith("/claim"):
            assert all(op["security"] == [{"deviceAgent": []}] for op in methods.values())


def test_claim_secrets_are_redacted_and_observation_cannot_contradict_its_status():
    claim = AgentClaim(
        invitation_id=uuid4(),
        invitation="a" * 43,
        credential="b" * 43,
        device_id=DEVICE,
    )
    for output in (repr(claim), claim.model_dump_json()):
        assert "a" * 43 not in output and "b" * 43 not in output
    with pytest.raises(ValidationError, match="fresh observation or a failure"):
        AgentHeartbeat(
            device_id=DEVICE,
            version="1.0.0",
            observation={"folders": []},
            error="identity_mismatch",
        )
    with pytest.raises(ValidationError, match="verified result"):
        AgentReceipt(device_id=DEVICE, status="applied", observed_paused=None)
