"""Request bodies for the API (credentials never appear in any schema)."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

MAX_DEVICES_PER_REQUEST = 500


class DiscoverRequest(BaseModel):
    timeout: int = Field(default=8, ge=2, le=30)


class IpRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=64)


class CheckIpRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=64)
    multicast: bool = True      # also test automatic (multicast) discovery
    connect: bool = False       # also try a control connection (only if paired)


class TargetRequest(BaseModel):
    target: str = Field(min_length=1, max_length=2000)
    confirm_large: bool = False     # 0.10.1: scanning more than 1,024 addresses needs an explicit yes


class AddDeviceRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=64)
    identifier: Optional[str] = Field(default=None, max_length=200)
    room_name: Optional[str] = Field(default=None, max_length=80)
    group: Optional[str] = Field(default=None, max_length=40)       # a group NAME (created if new)
    group_ids: List[int] = Field(default_factory=list, max_length=200)
    location: str = Field(default="", max_length=40)
    deck: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=1000)
    # how it was found: mdns | network_scan | manual | cached (validated server-side)
    sources: List[str] = Field(default_factory=list, max_length=8)
    # platform of the device being added (from the discovery result); omitted = detect (Apple TV first)
    provider: Optional[Literal["APPLE_TV", "ANDROID_TV"]] = None
    # 0.10.0: answer to a POSSIBLE_DUPLICATE warning (never merged automatically)
    duplicate_resolution: Optional[Literal["keep_separate", "merge"]] = None
    merge_into: Optional[int] = None
    location_id: Optional[int] = None
    tag_ids: List[int] = Field(default_factory=list, max_length=100)
    serial: Optional[str] = Field(default=None, max_length=80)
    mac: Optional[str] = Field(default=None, max_length=40)


class BulkAddRequest(BaseModel):
    items: List[AddDeviceRequest] = Field(min_length=1, max_length=MAX_DEVICES_PER_REQUEST)


class UpdateDeviceRequest(BaseModel):
    room_name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    group_ids: Optional[List[int]] = Field(default=None, max_length=200)   # replaces memberships
    location: Optional[str] = Field(default=None, max_length=40)
    deck: Optional[str] = Field(default=None, max_length=40)
    notes: Optional[str] = Field(default=None, max_length=1000)
    # 0.10.0
    location_id: Optional[int] = None            # 0 / null with the key present = unassigned
    tag_ids: Optional[List[int]] = Field(default=None, max_length=100)
    serial: Optional[str] = Field(default=None, max_length=80)
    mac: Optional[str] = Field(default=None, max_length=40)
    hostname: Optional[str] = Field(default=None, max_length=120)
    install_date: Optional[str] = Field(default=None, max_length=40)


class PairStartRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=64)
    protocol: Literal["companion"] = "companion"
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    provider: Optional[Literal["APPLE_TV", "ANDROID_TV"]] = None     # omitted = Apple TV (as before)


class PairFinishRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    pin: str = Field(min_length=1, max_length=12)


class PairCancelRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)


class CommandRequest(BaseModel):
    device_ids: List[int] = Field(default_factory=list, max_length=MAX_DEVICES_PER_REQUEST)
    # Optional: whole groups. The targets are the UNION of device_ids and every group's members.
    group_ids: List[int] = Field(default_factory=list, max_length=200)
    command: str = Field(min_length=1, max_length=40)
    params: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _has_targets(self) -> "CommandRequest":
        if not self.device_ids and not self.group_ids:
            raise ValueError("device_ids or group_ids is required")
        return self


class GroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    device_ids: List[int] = Field(default_factory=list, max_length=MAX_DEVICES_PER_REQUEST)


class GroupUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=400)


class GroupDevicesRequest(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=MAX_DEVICES_PER_REQUEST)


class FavouriteRequest(BaseModel):
    bundle_id: str = Field(min_length=3, max_length=300)
    name: str = Field(min_length=1, max_length=80)
    android_id: Optional[str] = Field(default=None, max_length=300)


class FleetActionRequest(BaseModel):
    """A saved quick action: a target plus one action. Run by the operator; there is no scheduling."""
    name: str = Field(min_length=1, max_length=60)
    target_type: str = Field(pattern="^(all|group|devices)$")
    target_ids: List[int] = Field(default_factory=list, max_length=500)
    action: str = Field(pattern="^(launch_app|command)$")
    params: Dict[str, Any] = Field(default_factory=dict)


class SettingsRequest(BaseModel):
    auto_open_browser: Optional[bool] = None
    refresh_interval: Optional[int] = Field(default=None, ge=0, le=3600)
    scan_concurrency: Optional[int] = Field(default=None, ge=8, le=256)
    scan_timeout_ms: Optional[int] = Field(default=None, ge=200, le=5000)
    connection_idle_seconds: Optional[int] = Field(default=None, ge=30, le=3600)
    background_discovery: Optional[bool] = None
    google_live_status: Optional[bool] = None
    theme: Optional[Literal["system", "dark", "light"]] = None   # 0.30.1


class DeviceIdsRequest(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=MAX_DEVICES_PER_REQUEST)


class NetflixConfirmRequest(BaseModel):
    device_id: int
    confirmed: bool  # YES / NO from the person looking at the TV


class NetflixSendTextRequest(BaseModel):
    device_ids: List[int] = Field(min_length=1, max_length=MAX_DEVICES_PER_REQUEST)
    # The only text ever sent is the fixed test string. The client must echo it
    # back to prove the confirmation dialog ("This will send: DESTINY TEST") was shown.
    confirm_text: str = Field(max_length=40)


class NetworkRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    cidr: str = Field(min_length=7, max_length=40)
    enabled: bool = True
    source: Literal["manual", "learned"] = "manual"    # "auto" is only ever set by interface detection


class FindRequest(BaseModel):
    # empty = FIND APPLE TVs (every strategy); ids = SCAN NOW for just those saved networks
    network_ids: Optional[List[int]] = Field(default=None, max_length=200)
    confirm_large: bool = False


class DismissOfferRequest(BaseModel):
    cidr: str = Field(min_length=7, max_length=40)


class NetworkUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    cidr: Optional[str] = Field(default=None, min_length=7, max_length=40)
    enabled: Optional[bool] = None


class ScanNetworksRequest(BaseModel):
    network_ids: Optional[List[int]] = Field(default=None, max_length=200)
    confirm_large: bool = False


class TestIpRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=64)


class TestIpsRequest(BaseModel):
    ips: str = Field(min_length=1, max_length=4000)      # one address per line (commas / spaces also accepted)


class BrandingRequest(BaseModel):
    site_name: Optional[str] = Field(default=None, max_length=60)
    system_name: Optional[str] = Field(default=None, max_length=60)
    locations: Optional[List[str]] = Field(default=None, max_length=200)


class LogoRequest(BaseModel):
    data_url: str = Field(min_length=20, max_length=2_000_000)


class SetupRequest(BaseModel):
    complete: bool
    site_name: Optional[str] = Field(default=None, max_length=60)


class RemoteKeyRequest(BaseModel):
    """Optional body of the fast remote route. pyatv InputAction names; default single_tap."""
    action: Optional[Literal["single_tap", "double_tap", "hold"]] = None
