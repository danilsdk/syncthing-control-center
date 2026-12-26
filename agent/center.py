"""Outbound HTTP client with fixed paths and no redirects or ambient proxies."""

import http.client
import json
from urllib.parse import urlsplit
from uuid import UUID

from app.agents import files_protocol as files
from app.agents import inventory_protocol as inventory
from app.agents import protocol as wire
from app.contracts.types import DTO
from pydantic import TypeAdapter, ValidationError

from agent.profile import Profile


class CenterError(Exception):
    def __init__(self, status: int = 0):
        self.status = status
        super().__init__(f"SCC center request unavailable ({status})")


class Center:
    def __init__(self, profile: Profile):
        self.origin = urlsplit(profile.center)
        self.credential = profile.credential.get_secret_value()

    def request[T: DTO](
        self,
        method: str,
        suffix: str,
        schema: type[T] | TypeAdapter | None,
        body: bytes | None = None,
        *,
        authenticate: bool = True,
    ) -> T | None:
        cls = (
            http.client.HTTPSConnection
            if self.origin.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = cls(self.origin.hostname, self.origin.port, timeout=5)
        headers = {"Accept": "application/json"}
        if authenticate:
            headers["Authorization"] = "Bearer " + self.credential
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, wire.PREFIX + suffix, body=body, headers=headers)
            response = connection.getresponse()
            if schema is None and response.status == 204:
                return None
            if schema is None or response.status != 200:
                raise CenterError(response.status)
            maximum = 512 * 1024
            data = response.read(maximum + 1)
            if len(data) > maximum:
                raise CenterError()
            if isinstance(schema, TypeAdapter):
                return schema.validate_json(data)
            return schema.model_validate_json(data)
        except (OSError, http.client.HTTPException, ValidationError):
            raise CenterError() from None
        finally:
            connection.close()

    def claim(self, invitation: wire.Token, agent_id: UUID, device_id: str) -> None:
        claim = wire.AgentClaim(
            invitation_id=agent_id,
            invitation=invitation,
            credential=self.credential,
            device_id=device_id,
        )
        # Pydantic masks secrets in ordinary JSON serialization.
        body = claim.model_dump(mode="json", exclude={"invitation", "credential"})
        body["invitation"] = claim.invitation.get_secret_value()
        body["credential"] = self.credential
        self.request("POST", "/claim", None, json.dumps(body).encode(), authenticate=False)

    def session(self) -> wire.AgentSession:
        return self.request("GET", "/session", wire.AgentSession)

    def heartbeat(self, heartbeat: wire.AgentHeartbeat) -> wire.AgentOffer:
        return self.request(
            "POST", "/heartbeat", wire.AgentOffer, heartbeat.model_dump_json().encode()
        )

    def start(self, command_id: UUID, identity: wire.AgentIdentity) -> wire.AgentLease:
        return self.request(
            "POST",
            f"/commands/{command_id}/start",
            wire.AgentLease,
            identity.model_dump_json().encode(),
        )

    def receipt(self, command_id: UUID, receipt: wire.AgentReceipt) -> None:
        self.request(
            "POST",
            f"/commands/{command_id}/receipt",
            None,
            receipt.model_dump_json().encode(),
        )

    def authorize_transfer(self, use: files.TransferUse) -> files.TransferPlan:
        return self.request(
            "POST",
            "/files/authorize",
            files.TransferPlan,
            use.model_dump_json().encode(),
        )

    def finish_transfer(self, use: files.TransferUse) -> None:
        self.request("POST", "/files/finish", None, use.model_dump_json().encode())

    def inventory_plans(self, request: inventory.InventoryRequest):
        return self.request(
            "POST",
            "/files/inventory",
            TypeAdapter(tuple[inventory.InventoryPlan, ...]),
            request.model_dump_json().encode(),
        )

    def report_inventory(self, report: inventory.InventoryReport):
        self.request("POST", "/files/inventory/report", None, report.model_dump_json().encode())

    def file_checks(self) -> tuple[files.VerificationPlan, ...]:
        return self.request(
            "POST", "/files/checks", TypeAdapter(tuple[files.VerificationPlan, ...])
        )

    def file_receipt(self, receipt: files.VerificationReceipt) -> None:
        self.request("POST", "/files/checks/receipt", None, receipt.model_dump_json().encode())
