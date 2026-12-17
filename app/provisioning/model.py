"""Vocabulary of the provisioning engine: methods, states, evidence levels, the device-code model."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class AuthMethod(str, Enum):
    DEVICE_CODE = "DEVICE_CODE"            # the TV shows a code the operator enters elsewhere
    TEXT_CREDENTIALS = "TEXT_CREDENTIALS"  # e-mail / password typed into the TV's own login screen
    ACCOUNT_LINK = "ACCOUNT_LINK"          # a documented account-linking flow
    MANUAL_ASSISTED = "MANUAL_ASSISTED"    # the operator does the step, the controller tracks it
    UNSUPPORTED = "UNSUPPORTED"


class MethodState(str, Enum):
    """Availability of a method FOR A GIVEN APPLICATION AND PLATFORM. Must come from capability research or
    testing: UNKNOWN is a legitimate, honest answer and is never shown as a failure."""
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


class EvidenceLevel(str, Enum):
    """How much we actually know about a feature. Never promote a level without the evidence for it."""
    IMPLEMENTED = "IMPLEMENTED"            # the code path exists; no test beyond unit level
    SIMULATED = "SIMULATED"                # exercised against the test simulators only
    HARDWARE_TESTED = "HARDWARE_TESTED"    # confirmed on real hardware (recorded by the operator)
    UNSUPPORTED = "UNSUPPORTED"            # not possible through any supported interface
    UNKNOWN = "UNKNOWN"                    # not investigated, or not testable yet


class ProvState(str, Enum):
    """Per-device state machine."""
    QUEUED = "QUEUED"
    LAUNCHING_APP = "LAUNCHING_APP"
    WAITING_FOR_APP = "WAITING_FOR_APP"
    DETECTING_AUTH_STATE = "DETECTING_AUTH_STATE"
    ALREADY_AUTHENTICATED = "ALREADY_AUTHENTICATED"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    DETECTING_LOGIN_METHOD = "DETECTING_LOGIN_METHOD"
    WAITING_FOR_TEXT_FIELD = "WAITING_FOR_TEXT_FIELD"
    ENTERING_USERNAME = "ENTERING_USERNAME"
    ENTERING_PASSWORD = "ENTERING_PASSWORD"
    WAITING_FOR_DEVICE_CODE = "WAITING_FOR_DEVICE_CODE"
    DEVICE_CODE_AVAILABLE = "DEVICE_CODE_AVAILABLE"
    WAITING_FOR_AUTHORIZATION = "WAITING_FOR_AUTHORIZATION"
    AUTHORIZING = "AUTHORIZING"
    WAITING_FOR_PROFILE = "WAITING_FOR_PROFILE"
    SELECTING_PROFILE = "SELECTING_PROFILE"
    VERIFYING = "VERIFYING"
    SUCCESS = "SUCCESS"
    REQUIRES_USER_ACTION = "REQUIRES_USER_ACTION"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


S = ProvState
TERMINAL = frozenset({S.SUCCESS, S.FAILED, S.CANCELLED})
# States where a device is waiting for a PERSON, not working: it does not hold a worker slot.
PARKED = frozenset({S.REQUIRES_USER_ACTION})
ACTIVE = frozenset(set(ProvState) - TERMINAL - PARKED - {S.QUEUED})

_ANY_ACTIVE_NEXT = {S.FAILED, S.CANCELLED, S.REQUIRES_USER_ACTION}
# Allowed moves. A strategy does not need every state; it may only take these edges. Anything else raises
# InvalidTransition, which is how "advancing state because a command did not throw" gets caught in tests.
TRANSITIONS: Dict[ProvState, frozenset] = {
    S.QUEUED: frozenset({S.LAUNCHING_APP, S.CANCELLED, S.FAILED}),
    S.LAUNCHING_APP: frozenset({S.WAITING_FOR_APP} | _ANY_ACTIVE_NEXT),
    S.WAITING_FOR_APP: frozenset({S.DETECTING_AUTH_STATE} | _ANY_ACTIVE_NEXT),
    S.DETECTING_AUTH_STATE: frozenset({S.ALREADY_AUTHENTICATED, S.LOGIN_REQUIRED, S.WAITING_FOR_PROFILE} | _ANY_ACTIVE_NEXT),
    S.ALREADY_AUTHENTICATED: frozenset({S.VERIFYING, S.WAITING_FOR_PROFILE, S.SUCCESS} | _ANY_ACTIVE_NEXT),
    S.LOGIN_REQUIRED: frozenset({S.DETECTING_LOGIN_METHOD, S.WAITING_FOR_DEVICE_CODE, S.WAITING_FOR_TEXT_FIELD} | _ANY_ACTIVE_NEXT),
    S.DETECTING_LOGIN_METHOD: frozenset({S.WAITING_FOR_TEXT_FIELD, S.WAITING_FOR_DEVICE_CODE} | _ANY_ACTIVE_NEXT),
    S.WAITING_FOR_TEXT_FIELD: frozenset({S.ENTERING_USERNAME} | _ANY_ACTIVE_NEXT),
    S.ENTERING_USERNAME: frozenset({S.ENTERING_PASSWORD} | _ANY_ACTIVE_NEXT),
    S.ENTERING_PASSWORD: frozenset({S.AUTHORIZING, S.WAITING_FOR_PROFILE} | _ANY_ACTIVE_NEXT),
    S.WAITING_FOR_DEVICE_CODE: frozenset({S.DEVICE_CODE_AVAILABLE} | _ANY_ACTIVE_NEXT),
    S.DEVICE_CODE_AVAILABLE: frozenset({S.WAITING_FOR_AUTHORIZATION} | _ANY_ACTIVE_NEXT),
    S.WAITING_FOR_AUTHORIZATION: frozenset({S.AUTHORIZING, S.WAITING_FOR_PROFILE, S.VERIFYING} | _ANY_ACTIVE_NEXT),
    S.AUTHORIZING: frozenset({S.WAITING_FOR_PROFILE, S.VERIFYING} | _ANY_ACTIVE_NEXT),
    S.WAITING_FOR_PROFILE: frozenset({S.SELECTING_PROFILE, S.VERIFYING} | _ANY_ACTIVE_NEXT),
    S.SELECTING_PROFILE: frozenset({S.VERIFYING} | _ANY_ACTIVE_NEXT),
    S.VERIFYING: frozenset({S.SUCCESS} | _ANY_ACTIVE_NEXT),
    # A parked device is resumed by an operator checkpoint: it continues from where the answer leads.
    S.REQUIRES_USER_ACTION: frozenset({S.DETECTING_AUTH_STATE, S.ALREADY_AUTHENTICATED, S.LOGIN_REQUIRED, S.WAITING_FOR_DEVICE_CODE,
                                       S.DEVICE_CODE_AVAILABLE, S.WAITING_FOR_PROFILE, S.VERIFYING, S.SUCCESS, S.FAILED, S.CANCELLED,
                                       S.REQUIRES_USER_ACTION, S.WAITING_FOR_TEXT_FIELD, S.ENTERING_USERNAME, S.ENTERING_PASSWORD}),
    S.SUCCESS: frozenset(),
    S.FAILED: frozenset({S.QUEUED}),          # only via retry
    S.CANCELLED: frozenset({S.QUEUED}),       # only via retry
}


class InvalidTransition(Exception):
    pass


class RunStatus(str, Enum):
    """What is remembered per device and application between runs (the provisioning_status table)."""
    UNKNOWN = "UNKNOWN"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    PROVISIONING = "PROVISIONING"
    AUTHENTICATED = "AUTHENTICATED"
    PROFILE_REQUIRED = "PROFILE_REQUIRED"
    PROVISIONED = "PROVISIONED"
    REQUIRES_ACTION = "REQUIRES_ACTION"
    FAILED = "FAILED"
    RE_PROVISION_REQUIRED = "RE_PROVISION_REQUIRED"   # 0.10.0: a replacement device - nothing carries over


@dataclass
class MethodReport:
    state: MethodState
    evidence: EvidenceLevel = EvidenceLevel.UNKNOWN
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"state": self.state.value, "evidence": self.evidence.value, "note": self.note}


@dataclass
class DeviceCodeChallenge:
    """What a device-code (activation) flow looks like. EVERY value except device_id / application_id may be
    None: when no supported interface provides a value, it is None. Nothing is ever invented."""
    device_id: int
    application_id: str
    user_code: Optional[str] = None
    verification_uri: Optional[str] = None
    verification_uri_complete: Optional[str] = None
    expires_at: Optional[str] = None
    retrieval_method: str = "UNKNOWN"      # MANUAL_ENTRY (typed by the operator) | LIBRARY_API | UNKNOWN

    def to_dict(self, include_code: bool = True) -> Dict[str, Any]:
        d = asdict(self)
        if not include_code:
            d["user_code"] = None
        return d


@dataclass
class Checkpoint:
    """A question for the operator: what is on the television? Answers are non-sensitive workflow facts."""
    kind: str = "SCREEN"                     # SCREEN | ACTIVATION_CODE
    prompt: str = ""
    options: List[str] = field(default_factory=list)


SCREEN_CHOICES = ["HOME", "PROFILE_PICKER", "SIGN_IN", "ACTIVATION_CODE", "ERROR", "OTHER"]      # what a screen checkpoint offers
SCREEN_OPTIONS = ["HOME", "PROFILE_PICKER", "SIGN_IN", "USERNAME_FIELD_READY", "PASSWORD_FIELD_READY", "ACTIVATION_CODE", "ERROR", "OTHER"]
