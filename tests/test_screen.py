from piplayer.__main__ import screen_attached


def connectors(tmp_path, **status):
    for name, s in status.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "status").write_text(s + "\n")
    return str(tmp_path)


def test_no_drm_means_not_a_pi(tmp_path):
    assert screen_attached(str(tmp_path)) is None


def test_waits_with_hdmi_unplugged(tmp_path):
    drm = connectors(tmp_path, **{"card1-HDMI-A-1": "disconnected", "card1-HDMI-A-2": "disconnected",
                                  "card1-Writeback-1": "unknown"})
    assert screen_attached(drm) is False


def test_either_hdmi_port_or_a_panel_counts(tmp_path):
    assert screen_attached(connectors(tmp_path, **{"card1-HDMI-A-1": "disconnected",
                                                   "card1-HDMI-A-2": "connected"})) is True
    (tmp_path / "panel").mkdir()
    assert screen_attached(connectors(tmp_path / "panel", **{"card2-SPI-1": "unknown"})) is True
