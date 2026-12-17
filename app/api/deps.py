from __future__ import annotations

from typing import Any, Dict, List, Sequence

from fastapi import Request

from app.database.db import Database
from app.services.apple_tv import AppleTVDevice, AppleTVManager
from app.services.errors import CommandResult, translate_error, technical
from app.services.fleet import device_for_row


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: Dict[str, Any] | None = None):
        self.status, self.code, self.message, self.extra = status, code, message, extra or {}


def manager_of(request: Request) -> AppleTVManager:
    return request.app.state.manager


def jobs_of(request: Request):
    return request.app.state.jobs


def discovery_of(request: Request):
    return request.app.state.discovery


def db_of(request: Request) -> Database:
    return request.app.state.db


def device_or_404(request: Request, device_id: int) -> tuple[Dict[str, Any], AppleTVDevice]:
    row = db_of(request).get_device(device_id)
    if row is None:
        raise ApiError(404, "NOT_FOUND", "DEVICE NOT FOUND")
    return row, device_for_row(manager_of(request), row)


def devices_for_ids(request: Request, ids: Sequence[int]):
    """Resolve ids -> (rows, devices, missing ids), preserving order and de-duplicating."""
    seen, rows, devs, missing = set(), [], [], []
    for i in ids:
        if i in seen:
            continue
        seen.add(i)
        row = db_of(request).get_device(i)
        if row is None:
            missing.append(i)
            continue
        rows.append(row)
        devs.append(device_for_row(manager_of(request), row))
    return rows, devs, missing


def targets_for(request: Request, device_ids: Sequence[int], group_ids: Sequence[int]):
    """Devices for a request that names devices and/or whole groups: the UNION, each once."""
    ids = list(device_ids) + [d for d in db_of(request).devices_in_groups(group_ids)]
    return devices_for_ids(request, ids)


def group_api_error(exc: Exception) -> "ApiError":
    from app.database.db import GroupError
    if isinstance(exc, GroupError):
        return ApiError(409 if exc.code == "DUPLICATE" else 422, exc.code, exc.message)
    raise exc


def device_for_row_of(request: Request, row: Dict[str, Any]) -> AppleTVDevice:
    return device_for_row(manager_of(request), row)


def not_found_result(device_id: int, command: str) -> CommandResult:
    return CommandResult(device_id=device_id, name=f"#{device_id}", ip="", command=command, ok=False,
                         code="NOT_FOUND", message="DEVICE NOT FOUND")


def api_error_from(exc: BaseException, command: str = "", status: int = 502) -> ApiError:
    code, message = translate_error(exc, command)
    import logging

    logging.getLogger("atvfc.api").warning("api error cmd=%s code=%s error=%s", command, code,
                                             technical(exc))
    return ApiError(status, code, message)
