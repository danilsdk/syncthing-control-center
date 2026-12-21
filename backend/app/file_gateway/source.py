"""Verify the assigned server copy through the shared Syncthing adapter."""

from pathlib import PurePosixPath
from urllib.parse import quote

from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError, NodeConnection
from app.syncthing_adapter.client import HttpSyncthingAdapter


def hidden():
    return AppError(404, "file_target_unavailable", "File gateway is unavailable for this folder")


class FileSourceAdapter(HttpSyncthingAdapter):
    def verify(self, target):
        with self._operation():
            folder_id = self._folder_id(target.syncthing_folder_id)
            self._status()
            config = self._json("/rest/config/folders/" + quote(folder_id, safe=""), timeout=2)
            folder = self._folder(config)
            path = config.get("path")
            if (
                folder.syncthing_folder_id != folder_id
                or folder.paused
                or folder.mode not in {"sendonly", "sendreceive"}
                or folder.device_ids is None
                or not isinstance(path, str)
                or str(PurePosixPath(path)) != target.syncthing_path
            ):
                raise hidden()
            return folder.device_ids


def verify_source(node_id, connection, target):
    configured = NodeConnection(
        node_id=node_id, base_url=connection.base_url, api_key=connection.api_key
    )
    adapter = FileSourceAdapter(configured, expected_device_id=target.device_id)
    try:
        return adapter.verify(target)
    except AdapterError as error:
        if error.code in {"identity_mismatch", "not_found"}:
            raise hidden() from None
        raise AppError(503, "file_source_unavailable", "File gateway source unavailable") from None
    finally:
        adapter.close()
