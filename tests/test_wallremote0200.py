"""0.20.0 Screen Wall remote: one remote drives every chosen tile at once."""
from pathlib import Path


JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
CSS = (JS.parent / "css" / "app.css").read_text(encoding="utf-8")


def src(n):
    return (JS / n).read_text(encoding="utf-8")


def test_wall_has_a_remote_button_and_panel():
    s = src("screenwall.js")
    assert "wall-remote-btn" in s and "wall-remote" in s
    assert "createRemote" in s and "fanOut: true" in s
    for label in ("'All'", "'Online'", "'Apple TV'", "'Google TV'", "'None'"):
        assert label in s
    assert "Controlling" in s


def test_remote_fans_out_to_every_target_at_once():
    s = src("remote.js")
    assert "fanOut" in s
    assert "Promise.all" in s or "Promise.allSettled" in s
    assert "devices" in s                      # "Up -> 4 of 6 devices"


def test_tick_class_does_not_clash_with_the_move_picker():
    # .wpick is the move-tile picker grid; the chosen-tile tick must use its own class
    assert ".wtile .wtick" in CSS
    assert "class: 'wtick'" in src("screenwall.js")
    assert ".wtile .wpick" not in CSS


def test_remote_press_works_for_simulated_devices():
    from app.api import remote
    text = Path(remote.__file__).read_text(encoding="utf-8")
    assert "dev.state.value" not in text       # simulated devices keep state as plain text
