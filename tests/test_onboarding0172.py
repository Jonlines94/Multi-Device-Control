"""0.17.2: correct tvOS versions for the renumbered releases; every identified Apple TV can be paired."""
from app.services.apple_tv import tvos_version
from app.services.onboarding import candidate_from_desc


def test_tvos_version_after_the_renumbering():
    assert tvos_version("19.x", "23K54") == "26.x"     # pyatv's guess for tvOS 26
    assert tvos_version("20.x", "24J100") == "27.x"    # ... and tvOS 27
    assert tvos_version("18.2", "22K155") == "18.2"    # known builds unchanged
    assert tvos_version("17.x", "21A1") == "17.x"
    assert tvos_version("26.1", "23K60") == "26.1"     # an exact version from pyatv's own table is kept
    assert tvos_version(None, None) is None


def _desc(**kw):
    d = {"address": "10.48.52.151", "name": "Owners Apple", "identifier": "AA:BB", "services": [],
         "companion_available": False, "companion_paired": False, "companion_candidates": [], "version": "26.x"}
    d.update(kw)
    return d


def test_port_not_seen_is_explained_and_pairable():
    c = candidate_from_desc(_desc(), "ip-probe")
    assert c["ready"] == "NO_COMPANION"
    assert c["identifier"] == "AA:BB"                  # the UI offers Add & pair when an identifier is known
    assert any("Add & pair searches for it again" in n for n in c["notes"])


def test_found_port_still_needs_pairing():
    c = candidate_from_desc(_desc(companion_available=True, companion_candidates=[49153]), "ip-probe")
    assert c["ready"] == "NEEDS_PAIRING"
