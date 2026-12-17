"""Application provisioning (0.9.0, Phase 1: framework + research).

A provider-independent engine that will, in later phases, sign many streaming devices in to an application account.
Device providers (AppleTVDevice, AndroidTVDevice) only expose CAPABILITIES; provisioners orchestrate them. No
application-specific logic lives in the device, connection or discovery code.

Phase 1 does not log in anywhere. See docs/APPLICATION_PROVISIONING.md.
"""
