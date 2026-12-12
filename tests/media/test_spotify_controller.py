"""Unit tests for SpotifyController."""

from __future__ import annotations

import io
import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest
from src.media.spotify_controller import (
    MPRIS_BUS_NAME,
    MPRIS_OBJECT_PATH,
    MPRIS_PLAYER_INTERFACE,
    SpotifyController,
    TrackInfo,
)


@pytest.fixture
def mock_bus():
    """Mock D-Bus session bus."""
    bus = MagicMock()
    bus.list_names.return_value = [MPRIS_BUS_NAME, "org.freedesktop.DBus"]
    return bus


def test_is_running(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    assert controller.is_running() is True

    mock_bus.list_names.return_value = ["org.freedesktop.DBus"]
    assert controller.is_running() is False


def test_ensure_running(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    # When already running
    assert controller.ensure_running() is True

    # When not running initially, simulate launch
    mock_bus.list_names.return_value = ["org.freedesktop.DBus"]
    with patch.object(controller, "launch_spotify", return_value=True), \
         patch.object(controller, "is_running", side_effect=[False, True]):
        assert controller.ensure_running(timeout_sec=1.0) is True


def test_playback_controls(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    mock_player = MagicMock()
    mock_props = MagicMock()
    mock_props.Get.return_value = "Paused"

    with patch.object(controller, "_get_player_interface", return_value=mock_player), \
         patch.object(controller, "_get_properties_interface", return_value=mock_props):
        assert controller.play() is True
        mock_player.PlayPause.assert_called_once()

        assert controller.pause() is True
        mock_player.Pause.assert_called_once()

        assert controller.play_pause() is True
        mock_player.PlayPause.assert_called()

        assert controller.next() is True
        mock_player.Next.assert_called_once()

        assert controller.previous() is True
        mock_player.Previous.assert_called_once()

        assert controller.stop() is True
        mock_player.Stop.assert_called_once()

        assert controller.open_uri("spotify:track:12345") is True
        mock_player.OpenUri.assert_called_once_with("spotify:track:12345")


def test_get_playback_status(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    mock_props = MagicMock()
    mock_props.Get.return_value = "Playing"

    with patch.object(controller, "_get_properties_interface", return_value=mock_props):
        status = controller.get_playback_status()
        assert status == "Playing"
        mock_props.Get.assert_called_once_with(MPRIS_PLAYER_INTERFACE, "PlaybackStatus")


def test_get_current_track(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    mock_props = MagicMock()
    mock_props.Get.return_value = {
        "xesam:title": "Bohemian Rhapsody",
        "xesam:artist": ["Queen"],
        "xesam:album": "A Night at the Opera",
        "xesam:url": "https://open.spotify.com/track/queen123",
        "mpris:trackid": "spotify:track:queen123",
    }

    with patch.object(controller, "_get_properties_interface", return_value=mock_props):
        track = controller.get_current_track()
        assert track is not None
        assert track.title == "Bohemian Rhapsody"
        assert track.artist == "Queen"
        assert track.album == "A Night at the Opera"
        assert track.track_id == "spotify:track:queen123"


def test_volume_controls():
    controller = SpotifyController()

    with patch("subprocess.run") as mock_run:
        # Test volume up
        assert controller.volume_up(5) is True
        mock_run.assert_called_with(
            ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"],
            check=True,
            capture_output=True,
        )

        # Test volume down
        assert controller.volume_down(10) is True
        mock_run.assert_called_with(
            ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"],
            check=True,
            capture_output=True,
        )

        # Test set volume clamped
        assert controller.set_volume(80) is True
        mock_run.assert_called_with(
            ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.80"],
            check=True,
            capture_output=True,
        )

        # Test mute
        assert controller.set_mute(True) is True
        mock_run.assert_called_with(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"],
            check=True,
            capture_output=True,
        )

        # Test unmute
        assert controller.set_mute(False) is True
        mock_run.assert_called_with(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
            check=True,
            capture_output=True,
        )

        # Test toggle mute
        assert controller.toggle_mute() is True
        mock_run.assert_called_with(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
            check=True,
            capture_output=True,
        )


def test_get_volume():
    controller = SpotifyController()
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
            returncode=0,
            stdout="Volume: 0.72\n",
        )
        vol, muted = controller.get_volume()
        assert vol == pytest.approx(0.72)
        assert muted is False

        mock_run.return_value = subprocess.CompletedProcess(
            args=["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
            returncode=0,
            stdout="Volume: 0.50 [MUTED]\n",
        )
        vol, muted = controller.get_volume()
        assert vol == pytest.approx(0.50)
        assert muted is True


def test_search_and_play_fallback(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "resolve_track_uri", return_value=None), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "minimize_window_async"):
        success = controller.search_and_play("stairway to heaven")
        assert success is True
        mock_open.assert_called_once_with("spotify:search:stairway%20to%20heaven")


def test_search_and_play_resolved(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "resolve_track_uri", return_value="spotify:track:xyz789"), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):
        success = controller.search_and_play("stairway to heaven")
        assert success is True
        mock_open.assert_called_once_with("spotify:track:xyz789")


def test_resolve_public_track_via_playlist_fallback(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch("urllib.request.urlopen") as mock_url, \
         patch.object(controller, "get_playlist_first_track", return_value="spotify:track:1KQc37jezhunxnOPhvdwSG"):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'<a href="https://open.spotify.com/playlist/0OXBwjCerpQLBWbOBKeOzr">Playlist</a>'
        mock_resp.__enter__.return_value = mock_resp
        mock_url.return_value = mock_resp

        res = controller._resolve_public_track_uri("a little bit tired of life")
        assert res == "spotify:track:1KQc37jezhunxnOPhvdwSG"


def test_minimize_window(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="1\n")
        assert controller.minimize_window() is True
        assert mock_run.called


def test_normalize_playlist_uri():
    assert SpotifyController._normalize_playlist_uri("spotify:playlist:37i9dQZF1DWWQRwui0ExPn") == "spotify:playlist:37i9dQZF1DWWQRwui0ExPn"
    assert SpotifyController._normalize_playlist_uri("https://open.spotify.com/playlist/37i9dQZF1DWWQRwui0ExPn?si=123") == "spotify:playlist:37i9dQZF1DWWQRwui0ExPn"
    assert SpotifyController._normalize_playlist_uri("37i9dQZF1DWWQRwui0ExPn") == "spotify:playlist:37i9dQZF1DWWQRwui0ExPn"


def test_resolve_personal_playlist(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller.my_playlists = {
        "workout": "spotify:playlist:workout123456789012",
        "chill vibes": "https://open.spotify.com/playlist/chill12345678901234567",
    }

    # Exact match
    uri = controller.resolve_playlist_uri("workout")
    assert uri == "spotify:playlist:workout123456789012"

    # Substring match
    uri2 = controller.resolve_playlist_uri("my chill vibes")
    assert uri2 == "spotify:playlist:chill12345678901234567"

    # Recents match
    uri3 = controller.resolve_playlist_uri("recents")
    assert "3Ws34tl1cAEPOcMRs6r4JL" in uri3


def test_play_playlist_uri_with_context(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller._playlist_tracks_cache["spotify:playlist:test123456"] = ["spotify:track:track12345"]

    with patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):
        success = controller.play_playlist_uri("spotify:playlist:test123456")
        assert success is True
        mock_open.assert_called_once_with("spotify:track:track12345")


def test_search_and_play_playlist(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "resolve_playlist_uri", return_value="spotify:playlist:lofi123456789012345678"), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):
        success = controller.search_and_play_playlist("lofi beats")
        assert success is True
        mock_open.assert_called_once_with("spotify:playlist:lofi123456789012345678")


def test_play_random_personal_playlist(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller.my_playlists = {
        "workout": "spotify:playlist:workout123456789012",
        "chill": "spotify:playlist:chill1234567890123456",
    }
    with patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):
        success, name = controller.play_random_personal_playlist()
        assert success is True
        assert name in ("Workout", "Chill")
        assert mock_open.called

        # Test search_and_play_playlist with "random_personal"
        mock_open.reset_mock()
        success2 = controller.search_and_play_playlist("random_personal")
        assert success2 is True
        assert mock_open.called


def test_playlist_rotation(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller.my_playlists = {
        "workout": "spotify:playlist:1111111111111111111111",
        "chill": "spotify:playlist:2222222222222222222222",
    }
    with patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):
        # Next 1
        name1 = controller.play_next_playlist()
        assert name1 == "Workout"
        mock_open.assert_called_with("spotify:playlist:1111111111111111111111")

        # Next 2
        name2 = controller.play_next_playlist()
        assert name2 == "Chill"
        mock_open.assert_called_with("spotify:playlist:2222222222222222222222")

        # Wrap around
        name3 = controller.play_next_playlist()
        assert name3 == "Workout"

        # Previous
        name_prev = controller.play_previous_playlist()
        assert name_prev == "Chill"


def test_video_controls(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    mock_bus.list_names.return_value = [
        "org.freedesktop.DBus",
        "org.mpris.MediaPlayer2.plasma-browser-integration",
        "org.mpris.MediaPlayer2.spotify",
    ]

    # Discover video player
    assert controller.find_active_video_player() == "org.mpris.MediaPlayer2.plasma-browser-integration"

    # Video next & previous
    mock_player_iface = MagicMock()
    with patch("dbus.Interface", return_value=mock_player_iface):
        assert controller.video_next() is True
        mock_player_iface.Next.assert_called_once()

        assert controller.video_previous() is True
        mock_player_iface.Previous.assert_called_once()


def test_play_random_music(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):

        # Hindi pool
        name_hi, lang_hi = controller.play_random_music(language="hindi")
        assert lang_hi == "Hindi"
        assert any(name_hi == p[0] for p in controller.HINDI_RANDOM_POOLS)
        assert mock_open.called

        # English pool
        name_en, lang_en = controller.play_random_music(language="english")
        assert lang_en == "English"
        assert any(name_en == p[0] for p in controller.ENGLISH_RANDOM_POOLS)

        # Auto pool
        name_auto, lang_auto = controller.play_random_music(language="auto")
        assert lang_auto in ("Hindi", "English")


def test_resolve_artist(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "_resolve_public_artist_playlist", return_value="spotify:playlist:37i9dQZF1DZ06evO4gTUOY"):
        assert controller.resolve_artist("Eminem") == "spotify:playlist:37i9dQZF1DZ06evO4gTUOY"

    with patch.object(controller, "_resolve_public_artist_playlist", return_value=None), \
         patch.object(controller, "_resolve_public_artist_uri", return_value="spotify:artist:7dGJo4pcD2V6oG8kP0tJRR"):
        assert controller.resolve_artist("Eminem") == "spotify:artist:7dGJo4pcD2V6oG8kP0tJRR"


def test_play_artist_with_context(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "resolve_artist", return_value="spotify:playlist:37i9dQZF1DZ06evO4gTUOY"), \
         patch.object(controller, "get_playlist_tracks", return_value=["spotify:track:15JINEqzVMv3SvJTAXAKED"]), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "minimize_window_async"):

        res = controller.play_artist("Eminem")
        assert res is True
        mock_open.assert_called_once_with("spotify:track:15JINEqzVMv3SvJTAXAKED")


def test_play_artist_fallback(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "resolve_artist", return_value=None), \
         patch.object(controller, "search_and_play", return_value=True) as mock_search:

        res = controller.play_artist("Unknown Artist")
        assert res is True
        mock_search.assert_called_once_with("Unknown Artist songs")


def test_play_something_else_in_artist_session(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller.my_playlists = {}
    controller._current_context_type = "artist"
    controller._current_context_name = "Eminem"
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "play_random_music", return_value=("Bollywood Top 50", "Hindi")) as mock_random:

        success, msg = controller.play_something_else()
        assert success is True
        assert msg == "Playing Bollywood Top 50"
        mock_random.assert_called_once_with(language="auto")


def test_play_something_else_in_artist_session_with_personal_playlist(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller.my_playlists = {"workout": "spotify:playlist:123"}
    controller._current_context_type = "artist"
    controller._current_context_name = "Eminem"
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "play_random_personal_playlist", return_value=(True, "Workout")) as mock_personal:

        success, msg = controller.play_something_else()
        assert success is True
        assert msg == "Playing your Workout playlist"
        mock_personal.assert_called_once()


def test_play_something_else_in_playlist_session(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    controller._current_context_type = "playlist"
    controller._current_context_name = "Bollywood Top 50"
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "_advance_mpris_next") as mock_advance:

        success, msg = controller.play_something_else()
        assert success is True
        assert msg == "Next track"
        mock_advance.assert_called_once()


def test_play_something_else_when_paused(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_playback_status", return_value="Paused"), \
         patch.object(controller, "play_random_music", return_value=("Today's Top Hits", "English")) as mock_random:

        success, msg = controller.play_something_else()
        assert success is True
        assert msg == "Playing Today's Top Hits"
        mock_random.assert_called_once_with(language="auto")


def test_next_on_single_song_playlist_triggers_smart_skip(mock_bus):
    from src.media.spotify_controller import TrackInfo

    controller = SpotifyController(dbus_bus=mock_bus)
    controller._active_playlist_tracks = ["spotify:track:single1"]
    current_track = TrackInfo(title="Single Track", artist="Artist", album="Album", track_id="single1", uri="spotify:track:single1")

    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_current_track", return_value=current_track), \
         patch.object(controller, "_advance_mpris_next") as mock_advance, \
         patch.object(controller, "play_something_else") as mock_skip:

        res = controller.next()
        assert res is True
        mock_advance.assert_called_once()
        mock_skip.assert_called_once()


def test_next_advances_through_active_playlist_tracks(mock_bus):
    from src.media.spotify_controller import TrackInfo

    controller = SpotifyController(dbus_bus=mock_bus)
    controller._active_playlist_tracks = ["spotify:track:t1", "spotify:track:t2", "spotify:track:t3"]
    controller._active_playlist_index = 0
    # Simulate native Next not advancing track (stalemate)
    stuck_track = TrackInfo(title="Track 1", artist="Artist", album="Album", track_id="t1", uri="spotify:track:t1")

    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "get_current_track", return_value=stuck_track), \
         patch.object(controller, "_advance_mpris_next"), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"):

        res = controller.next()
        assert res is True
        mock_open.assert_called_once_with("spotify:track:t2")
        assert controller._active_playlist_index == 1


def test_get_playlist_tracks_extraction(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    mock_html = (
        '<html><script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"state":{"data":{"entity":{"trackList":['
        '{"uri":"spotify:track:trackA"},'
        '{"uri":"spotify:track:trackB"}'
        ']}}}}}}</script></html>'
    )

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.read.return_value = mock_html.encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        tracks = controller.get_playlist_tracks("spotify:playlist:test_list")
        assert tracks == ["spotify:track:trackA", "spotify:track:trackB"]
        assert controller.get_playlist_first_track("spotify:playlist:test_list") == "spotify:track:trackA"


def test_play_artist_shuffles_and_starts_watcher(mock_bus):
    controller = SpotifyController(dbus_bus=mock_bus)
    sample_tracks = [f"spotify:track:track_{i}" for i in range(10)]

    with patch.object(controller, "ensure_running", return_value=True), \
         patch.object(controller, "resolve_artist", return_value="spotify:playlist:artist_hits"), \
         patch.object(controller, "get_playlist_tracks", return_value=sample_tracks), \
         patch.object(controller, "open_uri", return_value=True) as mock_open, \
         patch.object(controller, "get_playback_status", return_value="Playing"), \
         patch.object(controller, "start_playback_watcher") as mock_start_watcher:

        res = controller.play_artist("Alan Walker")
        assert res is True
        assert len(controller._active_playlist_tracks) == 10
        mock_start_watcher.assert_called_once()
        mock_open.assert_called_once()
        # The chosen track must be one of the sample tracks
        opened_track = mock_open.call_args[0][0]
        assert opened_track in sample_tracks


