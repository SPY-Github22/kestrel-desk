"""Unit tests for IntentParser."""

import pytest
from src.core.intent_parser import IntentParser, IntentType, parse_confirmation_reply, parse_spoken_number


@pytest.fixture
def parser():
    return IntentParser()


def test_parse_spoken_number():
    assert parse_spoken_number("50") == 50
    assert parse_spoken_number("85%") == 85
    assert parse_spoken_number("0") == 0
    assert parse_spoken_number("100") == 100
    assert parse_spoken_number("150") == 100  # clamped
    assert parse_spoken_number("twenty") == 20
    assert parse_spoken_number("fifty") == 50
    assert parse_spoken_number("half") == 50
    assert parse_spoken_number("maximum") == 100
    assert parse_spoken_number("seventy five") == 75
    assert parse_spoken_number("something else") is None


def test_playback_intents(parser):
    # Plain play / resume
    for text in [
        "play",
        "resume",
        "continue",
        "unpause",
        "unpause music",
        "unpause the music",
        "alexa play please",
        "the play",
        "play a song",
        "play the song",
        "play the music",
        "play it",
        "resume music",
        "resume the music",
        "resume the song",
        "resume it",
        "continue playing",
        "continue music",
        "keep playing",
        "uh play",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY, f"Failed for '{text}'"

    # Random music playback (multilingual)
    for text in [
        "play some music",
        "play music",
        "play songs",
        "play some songs",
        "play random music",
        "play random songs",
        "play a random song",
        "play a random track",
        "play random track",
        "play something",
        "play anything",
        "shuffle music",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_RANDOM_MUSIC, f"Failed for '{text}'"
        assert res.query == "auto"

    for text in [
        "play english music",
        "play some english songs",
        "play music in english",
        "start english music",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_RANDOM_MUSIC, f"Failed for '{text}'"
        assert res.query == "english"

    for text in [
        "play hindi music",
        "play some hindi songs",
        "play bollywood songs",
        "play punjabi music",
        "kuch gaane bajao",
        "gaane bajao",
        "kuch music bajao",
        "koi gaana bajao",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_RANDOM_MUSIC, f"Failed for '{text}'"
        assert res.query == "hindi"

    # Pause / stop
    for text in [
        "pause",
        "stop",
        "hold on",
        "pause music",
        "pause the music",
        "pause the song",
        "pause it",
        "pause playing",
        "stop music",
        "stop the music",
        "stop the song",
        "stop it",
        "stop playing",
        "shut up",
        "be quiet",
        "cut the music",
        "turn off the music",
        "hey alexa stop",
        "please pause",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PAUSE, f"Failed for '{text}'"

    # Next / skip
    for text in [
        "next",
        "skip",
        "next song",
        "skip song",
        "next track",
        "skip track",
        "play next",
        "play next song",
        "play next track",
        "play the next song",
        "play the next track",
        "skip to next song",
        "go to next song",
        "play another song",
        "play another track",
        "play different song",
        "play a different song",
        "play a new song",
        "play new song",
        "change the song",
        "change song",
        "switch song",
        "switch the track",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.NEXT, f"Failed for '{text}'"

    # Previous / back
    for text in [
        "previous",
        "prev",
        "previous song",
        "prev song",
        "previous track",
        "go back",
        "last song",
        "back",
        "play previous",
        "play prev",
        "play previous song",
        "play prev song",
        "play previous track",
        "play the previous song",
        "play the previous track",
        "play last song",
        "play the last song",
        "go to previous song",
        "go back to previous song",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PREVIOUS, f"Failed for '{text}'"

    # Next / skip video
    for text in [
        "next video",
        "skip video",
        "next the video",
        "skip the video",
        "next clip",
        "skip clip",
        "play next video",
        "go to next video",
        "alexa skip video",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.NEXT_VIDEO, f"Failed for '{text}'"

    # Previous / back video
    for text in [
        "previous video",
        "prev video",
        "last video",
        "back video",
        "previous the video",
        "go back to the previous video",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PREVIOUS_VIDEO, f"Failed for '{text}'"

    # Next / switch playlist
    for text in [
        "next playlist",
        "skip playlist",
        "next the playlist",
        "skip the playlist",
        "switch playlist",
        "switch the playlist",
        "change playlist",
        "another playlist",
        "switch to next playlist",
        "play next playlist",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.NEXT_PLAYLIST, f"Failed for '{text}'"

    # Previous / back playlist
    for text in [
        "previous playlist",
        "prev playlist",
        "last playlist",
        "previous the playlist",
        "switch to previous playlist",
        "go back to the previous playlist",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.PREVIOUS_PLAYLIST, f"Failed for '{text}'"


def test_volume_intents(parser):
    # Volume up
    for text in [
        "volume up",
        "turn it up",
        "increase volume",
        "raise the volume",
        "louder",
        "turn up the volume",
        "turn volume up",
        "turn the volume up",
        "turn up",
        "turn up volume",
        "make it louder",
        "sound up",
        "boost volume",
        "crank up volume",
        "change volume",
        "adjust volume",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.VOLUME_UP, f"Failed for '{text}'"
        assert res.value == 10

    # Volume up with custom step
    res = parser.parse("volume up by 15 percent")
    assert res.intent == IntentType.VOLUME_UP
    assert res.value == 15

    # Volume down
    for text in [
        "volume down",
        "turn it down",
        "decrease the volume",
        "lower volume",
        "drop volume",
        "drop the volume",
        "reduce volume",
        "quieter",
        "softer",
        "turn volume down",
        "turn the volume down",
        "turn down",
        "turn down volume",
        "make it softer",
        "make it quieter",
        "sound down",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.VOLUME_DOWN, f"Failed for '{text}'"
        assert res.value == 10

    # Volume down with custom step
    res = parser.parse("volume down by 10")
    assert res.intent == IntentType.VOLUME_DOWN
    assert res.value == 10

    # Set specific volume
    res1 = parser.parse("set volume to 60 percent")
    assert res1.intent == IntentType.SET_VOLUME
    assert res1.value == 60

    res2 = parser.parse("volume to 40")
    assert res2.intent == IntentType.SET_VOLUME
    assert res2.value == 40

    res3 = parser.parse("turn volume to seventy")
    assert res3.intent == IntentType.SET_VOLUME
    assert res3.value == 70

    res4 = parser.parse("set volume to maximum")
    assert res4.intent == IntentType.SET_VOLUME
    assert res4.value == 100

    res5 = parser.parse("change volume to 50")
    assert res5.intent == IntentType.SET_VOLUME
    assert res5.value == 50

    res6 = parser.parse("set sound to 30")
    assert res6.intent == IntentType.SET_VOLUME
    assert res6.value == 30


def test_mute_intents(parser):
    for text in ["mute", "silence", "mute sound", "mute volume", "quiet"]:
        res = parser.parse(text)
        assert res.intent == IntentType.MUTE, f"Failed for '{text}'"

    for text in ["unmute", "unmute sound", "turn sound back on"]:
        res = parser.parse(text)
        assert res.intent == IntentType.UNMUTE, f"Failed for '{text}'"

    res = parser.parse("toggle mute")
    assert res.intent == IntentType.TOGGLE_MUTE


def test_search_and_play_intents(parser):
    test_cases = [
        ("play bohemian rhapsody", "bohemian rhapsody"),
        ("play song hotel california", "hotel california"),
        ("play track starboy", "starboy"),
        ("play some pink floyd", "pink floyd"),
        ("put on daft punk", "daft punk"),
        ("listen to coldplay", "coldplay"),
        ("alexa please play radioactive by imagine dragons", "radioactive by imagine dragons"),
        ("can you play shape of you spotify", "shape of you"),
        ("play song carrier", "Khairiyat"),
        ("play khariyat", "Khairiyat"),
    ]
    for text, expected_query in test_cases:
        res = parser.parse(text)
        assert res.intent == IntentType.SEARCH_AND_PLAY, f"Failed for '{text}'"
        assert res.query == expected_query, f"Expected '{expected_query}' but got '{res.query}'"


def test_what_is_playing_intents(parser):
    for text in [
        "what is playing",
        "what's playing",
        "which song are you playing",
        "what song are you playing",
        "what are you playing",
        "what are you playing right now",
        "which song are you playing right now",
        "which song is playing",
        "what song is playing",
        "what is currently playing",
        "what song is currently playing",
        "current song",
        "song name",
        "track info",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.WHAT_IS_PLAYING, f"Failed for '{text}'"


def test_recognize_song_intents(parser):
    for text in [
        "recognize this song",
        "recognize the song",
        "recognize song",
        "identify this song",
        "identify song",
        "guess this song",
        "guess my song",
        "guess song",
        "find this song",
        "find the song",
        "find song",
        "name this song",
        "shazam",
        "shazam this song",
        "detect this song",
        "listen to this song",
        "listen to me sing",
        "listen to my song",
        "listen and find this song",
        "search this song",
    ]:
        res = parser.parse(text)
        assert res.intent == IntentType.RECOGNIZE_SONG, f"Failed for '{text}'"


def test_fallback_song_search_intents(parser):
    # Spotify song search requires explicit 'play' / 'song' / 'gaana' phrasing
    assert parser.parse("channa mere ya").intent == IntentType.UNKNOWN
    assert parser.parse("kesariya").intent == IntentType.UNKNOWN
    assert parser.parse("tum hi ho").intent == IntentType.UNKNOWN
    assert parser.parse("increase fan speed").intent == IntentType.UNSUPPORTED_HARDWARE

    res1 = parser.parse("play channa mere ya")
    assert res1.intent == IntentType.SEARCH_AND_PLAY
    assert res1.query == "Channa Mereya"

    res2 = parser.parse("play kesariya")
    assert res2.intent == IntentType.SEARCH_AND_PLAY
    assert res2.query == "kesariya"

    res3 = parser.parse("play tum hi ho")
    assert res3.intent == IntentType.SEARCH_AND_PLAY
    assert res3.query == "tum hi ho"


def test_hindi_devanagari_commands(parser):
    # Test Whisper Hindi transcribed outputs
    res1 = parser.parse("प्ले मुस्काने जोटी हैं")
    assert res1.intent == IntentType.SEARCH_AND_PLAY
    assert res1.query == "मुस्काने जोटी हैं"

    res2 = parser.parse("प्ले मुस्काने जूटी हैं")
    assert res2.intent == IntentType.SEARCH_AND_PLAY
    assert res2.query == "मुस्काने जूटी हैं"

    res3 = parser.parse("मुस्काने झूठी हैं बजाओ")
    assert res3.intent == IntentType.SEARCH_AND_PLAY
    assert res3.query == "मुस्काने झूठी हैं"

    res4 = parser.parse("आलेक्सा अपने मुस्काने जोटी हैं")
    assert res4.intent == IntentType.UNKNOWN

    res5 = parser.parse("रोको")
    assert res5.intent == IntentType.PAUSE

    res6 = parser.parse("बंद करो")
    assert res6.intent == IntentType.PAUSE


def test_hindi_hinglish_random_music_intents(parser):
    # Test random music Hindi / Hinglish phrases like "alexa, koi gaana bajo do"
    phrases = [
        "alexa, koi gaana bajo do",
        "alexa, koi gaana bajao do",
        "koi gaana baja do",
        "koi gana chala do",
        "koi gana bajao",
        "koi gana",
        "kuch accha sunao",
        "koi accha gana baja do",
        "कोई गाना बजा दो",
        "कोई गाना बजाओ",
        "कोई गाना चला दो",
        "कोई गाना सुना दो",
        "गाना बजाओ",
        "कुछ अच्छा सुनाओ",
    ]
    for p in phrases:
        res = parser.parse(p)
        assert res.intent == IntentType.PLAY_RANDOM_MUSIC, f"Failed for {p}: {res.intent}"
        assert res.query == "hindi", f"Failed query for {p}: {res.query}"

    # Trailing search should still work for explicit song names in Hinglish/Devanagari
    res_trailing1 = parser.parse("tum hi ho gaana bajao")
    assert res_trailing1.intent == IntentType.SEARCH_AND_PLAY
    assert res_trailing1.query == "tum hi ho"

    res_trailing2 = parser.parse("muskaane jhoothi hain bajao")
    assert res_trailing2.intent == IntentType.SEARCH_AND_PLAY
    assert res_trailing2.query == "muskaane jhoothi hain"



def test_playlist_intents(parser):
    test_cases = [
        ("play the playlist of arijit singh", "arijit singh"),
        ("play playlist bollywood top 50", "bollywood top 50"),
        ("play playlist of hans zimmer", "hans zimmer"),
        ("play playlist by taylor swift", "taylor swift"),
        ("play my playlist chill", "chill"),
        ("play my workout playlist", "workout"),
        ("play lofi beats playlist", "lofi beats"),
        ("listen to my favorites playlist", "favorites"),
        ("play playlist called punjabi party", "punjabi party"),
        ("play a playlist of coldplay", "coldplay"),
        ("play some playlist of jazz", "jazz"),
        ("play my playlist", "favorites"),
        ("play playlist", "favorites"),
        ("put on the playlist of carrier", "Khairiyat"),
        ("play some music from any of my playlists", "random_personal"),
        ("play music from my playlists", "random_personal"),
        ("play something from my playlists", "random_personal"),
        ("play from my playlists", "random_personal"),
        ("play any of my playlists", "random_personal"),
        ("play one of my playlists", "random_personal"),
        ("play from my playlist", "random_personal"),
        ("play my playlist recents", "recents"),
        ('play my playlist "recents"', "recents"),
        ("play my recents playlist", "recents"),
        ("up, play my playlist", "favorites"),
        ("up, play my playlist recents", "recents"),
        ("up, play something from my playlist", "random_personal"),
    ]
    for text, expected_query in test_cases:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_PLAYLIST, f"Failed for '{text}'"
        assert res.query == expected_query, f"Expected '{expected_query}' but got '{res.query}'"


def test_play_artist_intents(parser):
    test_cases = [
        ("play songs of eminem", "eminem"),
        ("play songs of taylor swift", "taylor swift"),
        ("play songs of arijit singh", "arijit singh"),
        ("play songs by coldplay", "coldplay"),
        ("play songs from the weeknd", "the weeknd"),
        ("play some songs of drake", "drake"),
        ("play some music by ed sheeran", "ed sheeran"),
        ("play music of mozart", "mozart"),
        ("play tracks by linkin park", "linkin park"),
        ("play eminem songs", "eminem"),
        ("play taylor swift songs", "taylor swift"),
        ("play justin bieber's songs", "justin bieber"),
        ("play artist kendrick lamar", "kendrick lamar"),
        ("put on songs of dua lipa", "dua lipa"),
        ("listen to songs by queen", "queen"),
        ("up, play songs of eminem", "eminem"),
    ]
    for text, expected_artist in test_cases:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_ARTIST, f"Failed for '{text}': got {res.intent}"
        assert res.query == expected_artist, f"Expected '{expected_artist}' but got '{res.query}'"


def test_play_something_else_intents(parser):
    phrases = [
        "play something else",
        "something else",
        "play something different",
        "play different music",
        "play other music",
        "put on something else",
        "start something else",
        "listen to something else",
        "up, play something else",
    ]
    for text in phrases:
        res = parser.parse(text)
        assert res.intent == IntentType.PLAY_SOMETHING_ELSE, f"Failed for '{text}': got {res.intent}"


def test_unknown_or_empty_intents(parser):
    assert parser.parse("").intent == IntentType.UNKNOWN
    assert parser.parse("   ").intent == IntentType.UNKNOWN
    # Conversational sentences must NEVER be converted to song playback!
    assert parser.parse("You might want to phrase it differently.").intent == IntentType.UNKNOWN
    assert parser.parse("I think dinner sounds good tonight").intent == IntentType.UNKNOWN
    assert parser.parse("can you hear me").intent == IntentType.UNKNOWN
    assert parser.parse("never mind").intent == IntentType.UNKNOWN
    assert parser.parse("cancel").intent == IntentType.UNKNOWN
    assert parser.parse("hello alexa").intent == IntentType.UNKNOWN


def test_explicit_search_and_song_commands(parser):
    res1 = parser.parse("search for believer")
    assert res1.intent == IntentType.SEARCH_AND_PLAY
    assert res1.query == "believer"

    res2 = parser.parse("find song starboy")
    assert res2.intent == IntentType.SEARCH_AND_PLAY
    assert res2.query == "starboy"

    res3 = parser.parse("song believer")
    assert res3.intent == IntentType.SEARCH_AND_PLAY
    assert res3.query == "believer"

    res4 = parser.parse("believer song")
    assert res4.intent == IntentType.SEARCH_AND_PLAY
    assert res4.query == "believer"

    # Bare unprefixed title no longer hijacks Spotify
    res5 = parser.parse("believer")
    assert res5.intent == IntentType.UNKNOWN

    # Phonetic Whisper & Devanagari variations for Believer
    for variant in [
        "Play deliver",
        "play deliver",
        "deliver song",
        "ले बिलीवर",
        "प्ले बिलीवर",
        "प्ले करो बिलीवर",
    ]:
        parsed = parser.parse(variant)
        assert parsed.intent == IntentType.SEARCH_AND_PLAY, f"Failed intent for {variant}: {parsed.intent}"
        assert parsed.query.lower() == "believer", f"Failed query for {variant}: {parsed.query}"


def test_tell_shut_up_intents(parser):
    # Test funny / easter egg: tell someone to shut up
    phrases = [
        ("alexa tell pragnay to shut up", "Pragnay"),
        ("alexa, tell pragnay to shut up", "Pragnay"),
        ("tell pragnay to shut up", "Pragnay"),
        ("alexa tell pranay to shut up", "Pragnay"),
        ("alexa tell pragnay to be quiet", "Pragnay"),
        ("alexa tell pragnay to shut the fuck up", "Pragnay"),
        ("alexa tell pregnant to shut up", "Pragnay"),
        ("tell pregnant to shut up", "Pragnay"),
        ("del pregnado shut up", "Pragnay"),
        ("alexa del pregnado shut up", "Pragnay"),
        ("तल प्रगने तो श़टव", "Pragnay"),
        ("तेल प्रगने तो शाटाग", "Pragnay"),
        ("तेल प्रगने तो श़ट़", "Pragnay"),
        ("टेल प्रगने टू शट अप", "Pragnay"),
        ("pragnay ko bolo chup ho jaye", "Pragnay"),
        ("tell bob to shut up", "Bob"),
        ("tell alice to be quiet", "Alice"),
    ]
    for text, expected_target in phrases:
        res = parser.parse(text)
        assert res.intent == IntentType.TELL_SHUT_UP, f"Failed for '{text}': got {res.intent}"
        assert res.query == expected_target, f"Failed target for '{text}': got {res.query}"


def test_how_are_you_intents(parser):
    # English phrasing
    english_phrases = [
        "how are you",
        "alexa how are you",
        "alexa, how are you doing?",
        "how are you feeling",
        "how are you today",
        "how is it going",
        "how's it going",
        "hows it going",
        "how are things",
        "how is everything",
        "how's everything",
        "whats up",
        "what's up",
        "what is up",
        "how do you do",
    ]
    for text in english_phrases:
        res = parser.parse(text)
        assert res.intent == IntentType.HOW_ARE_YOU, f"Failed for English '{text}': got {res.intent}"
        assert res.query == "english", f"Expected 'english' lang for '{text}', got {res.query}"

    # Hindi / Hinglish phrasing
    hindi_phrases = [
        "alexa kaise ho",
        "kaisi ho",
        "tum kaise ho",
        "aap kaise ho",
        "aap kaisi hain",
        "kya haal hai",
        "kya haal chaal hai",
        "kya chal raha hai",
        "sab theek hai",
        "अलेक्सा कैसे हो",
        "कैसी हो",
        "आप कैसे हो",
        "आप कैसी हैं",
        "क्या हाल है",
        "क्या हाल चाल है",
        "क्या चल रहा है",
        "सब ठीक है",
    ]
    for text in hindi_phrases:
        res = parser.parse(text)
        assert res.intent == IntentType.HOW_ARE_YOU, f"Failed for Hindi/Hinglish '{text}': got {res.intent}"
        assert res.query == "hindi", f"Expected 'hindi' lang for '{text}', got {res.query}"


def test_desktop_and_typing_intents(parser):
    # Open Notepad
    for phrase in [
        "open notepad",
        "alexa open notepad",
        "launch notepad",
        "open text editor",
        "open kwrite",
        "notepad kholo",
        "नोटपैड खोलो",
    ]:
        res = parser.parse(phrase)
        assert res.intent == IntentType.OPEN_NOTEPAD, f"Failed for '{phrase}': got {res.intent}"

    # Start Dictation
    for phrase in [
        "start typing",
        "alexa start typing",
        "start dictation",
        "dictation mode",
        "टाइपिंग शुरू करो",
    ]:
        res = parser.parse(phrase)
        assert res.intent == IntentType.START_DICTATION, f"Failed for '{phrase}': got {res.intent}"

    # Stop Dictation
    for phrase in [
        "stop typing",
        "alexa stop typing",
        "stop dictation",
        "done typing",
        "exit dictation",
        "टाइपिंग बंद करो",
    ]:
        res = parser.parse(phrase)
        assert res.intent == IntentType.STOP_DICTATION, f"Failed for '{phrase}': got {res.intent}"

    # Type Specific Text
    typing_tests = [
        ("type hello world", "hello world"),
        ("alexa type something something", "something something"),
        ("write this is a test", "this is a test"),
        ("type out Meeting with John at 3 PM", "Meeting with John at 3 PM"),
        ("टाइप करो नमस्ते", "नमस्ते"),
    ]
    for phrase, expected_text in typing_tests:
        res = parser.parse(phrase)
        assert res.intent == IntentType.TYPE_TEXT, f"Failed intent for '{phrase}': got {res.intent}"
        assert res.query == expected_text, f"Failed text for '{phrase}': expected '{expected_text}', got '{res.query}'"


def test_find_on_screen_intents(parser):
    visual_phrases = [
        "where to click to close notepad",
        "alexa, where do i click to close the notepad?",
        "where i can close firefox",
        "where can i close firefox",
        "where do i close notepad",
        "how i can close notepad",
        "show me where to click to close chrome",
        "how to close notepad",
        "how do i minimize firefox",
        "where is the close button for notepad",
        "find the close button",
        "find close notepad",
        "point to the close button on kwrite",
        "highlight address bar in chrome",
        "नोटपैड बंद करने के लिए कहाँ क्लिक करें",
        "क्लोज बटन कहाँ है",
        "notepad band karne ke liye kahan click kare",
    ]
    for phrase in visual_phrases:
        res = parser.parse(phrase)
        assert res.intent == IntentType.FIND_ON_SCREEN, f"Failed for '{phrase}': got {res.intent}"
        assert res.query

    # Verify music searches mentioning "find" are NOT swallowed by FIND_ON_SCREEN
    assert parser.parse("find song starboy").intent == IntentType.SEARCH_AND_PLAY
    assert parser.parse("find this song").intent == IntentType.RECOGNIZE_SONG


def test_system_window_timer_and_approximate_nlu_intents(parser):
    # Open any app
    res_ff = parser.parse("open firefox")
    assert res_ff.intent == IntentType.OPEN_APP
    assert res_ff.query == "firefox"

    # Keep song playback with 'start' intact
    assert parser.parse("start some music").intent == IntentType.PLAY_RANDOM_MUSIC

    # Brightness & Night Light & System status
    assert parser.parse("set brightness to 40").intent == IntentType.BRIGHTNESS_SET
    assert parser.parse("set brightness to 40").value == 40
    assert parser.parse("increase brightness by 15").intent == IntentType.BRIGHTNESS_UP
    assert parser.parse("dim the screen").intent == IntentType.BRIGHTNESS_DOWN
    assert parser.parse("the screen is way too bright turn it down").intent == IntentType.BRIGHTNESS_DOWN
    assert parser.parse("toggle night light").intent == IntentType.NIGHT_LIGHT_TOGGLE
    assert parser.parse("how much battery is left").intent == IntentType.BATTERY_STATUS
    assert parser.parse("what time is it").intent == IntentType.SYSTEM_TIME
    assert parser.parse("lock my screen").intent == IntentType.LOCK_SCREEN
    assert parser.parse("take a screenshot").intent == IntentType.SCREENSHOT

    # Timers
    res_t = parser.parse("set a 5 minute timer")
    assert res_t.intent == IntentType.TIMER_SET
    assert res_t.value == 300
    assert res_t.query is None
    res_t2 = parser.parse("set a 5 second timer")
    assert res_t2.intent == IntentType.TIMER_SET
    assert res_t2.value == 5
    assert res_t2.query is None
    res_t3 = parser.parse("set a 10 minute timer called pasta")
    assert res_t3.intent == IntentType.TIMER_SET
    assert res_t3.value == 600
    assert res_t3.query == "pasta"
    assert parser.parse("how much time left on timer").intent == IntentType.TIMER_STATUS
    assert parser.parse("cancel timer").intent == IntentType.TIMER_CANCEL

    # Window actions & Scroll & Explicit Click
    assert parser.parse("minimize firefox").query == "minimize:firefox"
    assert parser.parse("snap notepad to the left half").query == "snap_left:notepad"
    assert parser.parse("scroll down").intent == IntentType.SCROLL
    assert parser.parse("click ChatGPT tab").intent == IntentType.CLICK_ON_SCREEN


def test_split_chained_commands(parser):
    assert parser.split_chained_commands("open notepad and type hello world") == [
        "open notepad",
        "type hello world",
    ]
    assert parser.split_chained_commands("open notepad and type salt and pepper") == [
        "open notepad",
        "type salt and pepper",
    ]
    # Must NEVER break song names containing "and"
    assert parser.split_chained_commands("play rock and roll") == ["play rock and roll"]


def test_adversarial_safety_and_routing_collisions(parser):
    # Confirmation gate must NEVER confirm when negation/cancel words appear anywhere
    assert parse_confirmation_reply("yeah never mind") is False
    assert parse_confirmation_reply("ok cancel") is False
    assert parse_confirmation_reply("sure, don't do it") is False
    assert parse_confirmation_reply("yes cancel that") is False
    assert parse_confirmation_reply("ok don't go ahead") is False
    assert parse_confirmation_reply("no, wait, go ahead") is True
    assert parse_confirmation_reply("yes") is True
    assert parse_confirmation_reply("Okay Alexa, yes please") is True
    assert parse_confirmation_reply("Okay Alexa, open Firefox") is None
    assert parse_confirmation_reply("yes, what is the time") is None

    # 'start ...' timers & night light must beat OPEN_APP
    res_start_t = parser.parse("start a 5 minute timer")
    assert res_start_t.intent == IntentType.TIMER_SET
    assert res_start_t.value == 300
    assert parser.parse("start night light").intent == IntentType.NIGHT_LIGHT_TOGGLE

    # Song/idiom phrases must NOT trigger destructive/click/app commands
    assert parser.parse("hit me baby one more time").intent == IntentType.UNKNOWN
    assert parser.parse("play hit me baby one more time").intent == IntentType.SEARCH_AND_PLAY
    assert parser.parse("press play").intent == IntentType.PLAY
    assert parser.parse("open your eyes").intent == IntentType.UNKNOWN
    assert parser.parse("play open your eyes").intent == IntentType.SEARCH_AND_PLAY
    assert parser.parse("close to you").intent != IntentType.WINDOW_ACTION
    assert parser.parse("play close to you").intent == IntentType.SEARCH_AND_PLAY
    assert parser.parse("close enough").intent != IntentType.WINDOW_ACTION

    # Multi-digit clamping and falsy zero preservation
    b_zero = parser.parse("increase brightness by 0")
    assert b_zero.intent == IntentType.BRIGHTNESS_UP
    assert b_zero.value == 0
    b_high = parser.parse("set brightness to 9999")
    assert b_high.intent == IntentType.BRIGHTNESS_SET
    assert b_high.value == 100


def test_persistent_routine_intents_and_chain_protection(parser):
    utterance = "remember work mode means open kitty and snap firefox right"
    assert parser.split_chained_commands(utterance) == [utterance]

    saved = parser.parse(utterance)
    assert saved.intent == IntentType.SAVE_ROUTINE
    assert saved.query == "work mode||open kitty and snap firefox right"

    deleted = parser.parse("forget my routine work mode")
    assert deleted.intent == IntentType.DELETE_ROUTINE
    assert deleted.query == "work mode"

    listed = parser.parse("list my saved routines")
    assert listed.intent == IntentType.LIST_ROUTINES

    assert parser.parse("system status").intent == IntentType.SYSTEM_STATUS
    assert parser.parse("check disk space").intent == IntentType.SYSTEM_STATUS
    assert parser.parse("cpu and memory").intent == IntentType.SYSTEM_STATUS


def test_web_search_intents_and_local_priority(parser):
    w1 = parser.parse("search the web for arch linux paccache")
    assert w1.intent == IntentType.WEB_SEARCH
    assert w1.query == "arch linux paccache"

    w2 = parser.parse("what is the boiling point of gallium")
    assert w2.intent == IntentType.WEB_SEARCH

    w3 = parser.parse("who won the cricket match")
    assert w3.intent == IntentType.WEB_SEARCH

    # Existing Spotify search & local system queries must NOT be hijacked
    assert parser.parse("search for believer").intent == IntentType.SEARCH_AND_PLAY
    assert parser.parse("what time is it").intent == IntentType.SYSTEM_TIME
    assert parser.parse("how much battery is left").intent == IntentType.BATTERY_STATUS


def test_power_profile_and_unsupported_hardware_guards(parser):
    p1 = parser.parse("set power profile to performance")
    assert p1.intent == IntentType.POWER_PROFILE
    assert p1.query == "performance"

    p2 = parser.parse("battery saver mode")
    assert p2.intent == IntentType.POWER_PROFILE
    assert p2.query == "battery saver"

    hw1 = parser.parse("increase fan speed")
    assert hw1.intent == IntentType.UNSUPPORTED_HARDWARE
    assert hw1.query == "fan"

    hw2 = parser.parse("turn off wifi")
    assert hw2.intent == IntentType.RADIO_CONTROL
    assert hw2.value == 0
    assert hw2.query == "wifi"


def test_comma_and_wake_prefixed_joined_commands(parser):
    # Comma-separated clauses with leading "Alexa,"
    clauses = parser.split_chained_commands(
        "Alexa, open notepad, open chrome, put chrome on the right side then minimize notepad"
    )
    assert clauses == [
        "open notepad",
        "open chrome",
        "put chrome on the right side",
        "minimize notepad",
    ]

    snap_right = parser.parse("put chrome on the right side")
    assert snap_right.intent == IntentType.WINDOW_ACTION
    assert snap_right.query == "snap_right:chrome"

    # Confirmation with commas must NOT split into multi-step commands
    assert parser.split_chained_commands("no, wait, go ahead") == ["no, wait, go ahead"]


def test_full_complex_joined_workspace_sentence(parser):
    utterance = (
        "Alexa, open 2 terminals and open chrome, put chrome on the right side "
        "and the two terminals on the left 50/50 then open antigravity cli on one of the terminals"
    )
    clauses = parser.split_chained_commands(utterance)
    assert clauses == [
        "open 2 terminals",
        "open chrome",
        "put chrome on the right side",
        "the two terminals on the left 50/50",
        "open antigravity cli on one of the terminals",
    ]

    p0 = parser.parse(clauses[0])
    assert p0.intent == IntentType.OPEN_APP and p0.query == "terminal" and p0.value == 2

    p1 = parser.parse(clauses[1])
    assert p1.intent == IntentType.OPEN_APP and p1.query == "chrome" and p1.value is None

    p2 = parser.parse(clauses[2])
    assert p2.intent == IntentType.WINDOW_ACTION and p2.query == "snap_right:chrome"

    p3 = parser.parse(clauses[3])
    assert p3.intent == IntentType.SPLIT_WINDOWS and p3.query == "left:terminal" and p3.value == 2

    p4 = parser.parse(clauses[4])
    assert p4.intent == IntentType.RUN_IN_TERMINAL and p4.query == "antigravity" and p4.value == 0

    # Numeric extremes on instance counts clamp safely to 4 or reject 0
    p_999 = parser.parse("open 999 terminals")
    assert p_999.intent == IntentType.OPEN_APP and p_999.query == "terminal" and p_999.value == 4
    assert parser.parse("open 0 terminals").intent == IntentType.UNKNOWN

    # Punctuation/flags preserved for terminal CLI execution
    p_flags = parser.parse("run ls -la in terminal 2")
    assert p_flags.intent == IntentType.RUN_IN_TERMINAL
    assert p_flags.query == "ls -la"
    assert p_flags.value == 1

    # Bare 'turn off' / 'alexa turn off' pauses wake word without colliding with music/night light
    assert parser.parse("alexa turn off").intent == IntentType.STOP_LISTENING
    assert parser.parse("turn off").intent == IntentType.STOP_LISTENING
    assert parser.parse("stop listening").intent == IntentType.STOP_LISTENING
    assert parser.parse("turn on").intent == IntentType.START_LISTENING
    assert parser.parse("turn off the music").intent == IntentType.PAUSE
    assert parser.parse("turn off night light").intent == IntentType.NIGHT_LIGHT_TOGGLE

    # Conversational history recall & stepping back
    r1 = parser.parse("repeat what i said previously")
    assert r1.intent == IntentType.RECALL_HISTORY and r1.query == "latest"
    r2 = parser.parse("what did i say previously")
    assert r2.intent == IntentType.RECALL_HISTORY and r2.query == "latest"
    r3 = parser.parse("no like before that one")
    assert r3.intent == IntentType.RECALL_HISTORY and r3.query == "prev"
    r4 = parser.parse("the one before that")
    assert r4.intent == IntentType.RECALL_HISTORY and r4.query == "prev"
    assert parser.parse("previous").intent == IntentType.PREVIOUS




@pytest.mark.parametrize(("phrase", "intent", "query", "value"), [
    ("set system volume to zero", IntentType.SYSTEM_VOLUME, "set", 0),
    ("set system volume to -5", IntentType.SYSTEM_VOLUME, "set", 0),
    ("turn down master volume by 20 percent", IntentType.SYSTEM_VOLUME, "down", 20),
    ("unmute system audio", IntentType.SYSTEM_VOLUME, "unmute", None),
    ("speaker volume up", IntentType.SYSTEM_VOLUME, "up", 10),
    ("system volume status", IntentType.SYSTEM_VOLUME, "status", None),
    ("what's the system volume?", IntentType.SYSTEM_VOLUME, "status", None),
    ("mute my microphone", IntentType.MICROPHONE, "mute", None),
    ("is the mic muted?", IntentType.MICROPHONE, "status", None),
    ("wi-fi status", IntentType.RADIO_STATUS, "wifi", None),
    ("is bluetooth on", IntentType.RADIO_STATUS, "bluetooth", None),
    ("toggle Wi-Fi", IntentType.RADIO_CONTROL, "wifi", None),
    ("enable Bluetooth", IntentType.RADIO_CONTROL, "bluetooth", 1),
    ("turn Wi-Fi off", IntentType.RADIO_CONTROL, "wifi", 0),
    ("volume up", IntentType.VOLUME_UP, None, 10),
    ("mute", IntentType.MUTE, None, None),
])
def test_explicit_system_audio_and_radio_intents(parser, phrase, intent, query, value):
    parsed = parser.parse(phrase)
    assert (parsed.intent, parsed.query, parsed.value) == (intent, query, value)


def test_clipboard_and_chrome_routes_preserve_text_boundaries(parser):
    assert parser.parse("Alexa, read what I copied.").intent == IntentType.CLIPBOARD_READ
    assert parser.parse("look up what I just copied").intent == IntentType.CLIPBOARD_SEARCH
    address = "https://example.com/Case,Name?Mode=Read#Top"
    command = f"Alexa, open {address} in Chrome!"
    result = parser.parse(command)
    assert (result.intent, result.query) == (IntentType.OPEN_IN_CHROME, address)
    assert parser.split_chained_commands(command) == [command]
    assert parser.split_chained_commands("open firefox then open github.com in chrome") == [
        "open firefox", "open github.com in chrome",
    ]


def test_connection_intents_preserve_saved_profile_and_device_names(parser):
    for phrase, intent, name in (
        ("Alexa, connect Wi-Fi to Home: East", IntentType.WIFI_CONNECT, "Home: East"),
        ("connect to Wi-Fi network Office-5G", IntentType.WIFI_CONNECT, "Office-5G"),
        ("connect Bluetooth device Pixel Buds", IntentType.BLUETOOTH_CONNECT, "Pixel Buds"),
        ("can you connect to 00:11:22:33:44:55 via Bluetooth?", IntentType.BLUETOOTH_CONNECT, "00:11:22:33:44:55"),
    ):
        parsed = parser.parse(phrase)
        assert (parsed.intent, parsed.query) == (intent, name)

    quoted = 'connect Wi-Fi to "Home, East"'
    assert parser.parse(quoted).query == "Home, East"
    assert parser.split_chained_commands(quoted) == [quoted]
    assert parser.split_chained_commands("connect Wi-Fi to Home then open Chrome") == [
        "connect Wi-Fi to Home", "open Chrome",
    ]


@pytest.mark.parametrize(("phrase", "action", "target", "guide"), [
    ("Alexa, switch my tab to YouTube in Chrome", "switch", "youtube", False),
    ("switch to YouTube in Chrome", "switch", "youtube", False),
    ("go to the GitHub tab", "switch", "github", False),
    ("click the GitHub tab in Chrome", "switch", "github", False),
    ("where is the YouTube tab?", "switch", "youtube", True),
    ("where can i close my current chrome tab", "close", "current", True),
    ("where is the close button for my current Chrome tab", "close", "current", True),
    ("where is the tab close button in Chrome", "close", "current", True),
    ("where can I click the X to close just the current Chrome browser tab?", "close", "current", True),
    ("click the X on the current Chrome tab", "close", "current", False),
    ("close the GitHub tab", "close", "github", False),
    ("close all Chrome tabs", "bulk_close", "current", False),
    ("switch to tab two", "switch", "two", False),
    ("switch to the third tab", "switch", "third", False),
    ("next Chrome tab", "switch", "next", False),
    ("open a new tab in Chrome", "new", "current", False),
    ("which tab am I on", "current", "current", False),
    ("show me my tabs", "list", "current", False),
])
def test_browser_tab_actions_are_routed_before_window_and_media_actions(parser, phrase, action, target, guide):
    result = parser.parse(phrase)
    assert result.intent == IntentType.BROWSER_TAB
    assert (result.browser_tab.action, result.browser_tab.target, result.browser_tab.guide) == (action, target, guide)
    assert parser.parse("close Chrome").intent == IntentType.WINDOW_ACTION


def test_open_site_in_a_new_chrome_tab_stays_navigation(parser):
    result = parser.parse("open https://example.com/Case?Id=42 in a new Chrome tab")
    assert result.intent == IntentType.OPEN_IN_CHROME
    assert result.query == "https://example.com/Case?Id=42"


def test_firefox_named_visual_lookup_remains_available(parser):
    assert parser.parse("where is the GitHub tab in Firefox?").intent == IntentType.FIND_ON_SCREEN


@pytest.mark.parametrize(
    "phrase",
    [
        "alexa what can you do for me",
        "alexa what all can you do for me?",
        "what can you do",
        "what are your capabilities",
        "what features do you have",
        "what can i ask you to do",
        "help",
        "help me",
    ],
)
def test_help_capabilities_intent(parser, phrase):
    res = parser.parse(phrase)
    assert res.intent == IntentType.HELP


def test_help_prefix_does_not_swallow_specific_requests(parser):
    assert parser.parse("help me find the close button").intent == IntentType.FIND_ON_SCREEN


@pytest.mark.parametrize(
    "phrase",
    [
        "what is on my screen",
        "whats on my screen",
        "read my screen",
        "can you see my screen",
        "describe my screen",
        "what does that error say",
        "scan qr code on my screen",
        "look up whats on my screen",
        "open google lens",
    ],
)
def test_read_screen_intent(parser, phrase):
    res = parser.parse(phrase)
    assert res.intent == IntentType.READ_SCREEN


@pytest.mark.parametrize(
    "phrase",
    [
        "is this link safe",
        "is that qr code safe or not",
        "is it safe",
        "is what i copied safe",
        "check if bit.ly is safe",
    ],
)
def test_check_link_safety_intent(parser, phrase):
    assert parser.parse(phrase).intent == IntentType.CHECK_LINK_SAFETY


@pytest.mark.parametrize("phrase", ["hello", "hi", "hey there", "good morning"])
def test_greeting_phrases_map_to_how_are_you(parser, phrase):
    assert parser.parse(phrase).intent == IntentType.HOW_ARE_YOU


@pytest.mark.parametrize(("phrase", "mode"), [
    ("read what's on my screen", "generic"),
    ("read what’s on my screen", "generic"),
    ("summarize my screen", "summary"),
    ("read everything on my screen", "full"),
    ("where is my mouse", "pointer"),
    ("what's under my mouse", "pointer"),
    ("what am I pointing at", "pointer"),
    ("am I moving my mouse?", "motion"),
    ("what did I have open before this?", "history"),
    ("what was I just looking at?", "history"),
    ("read the errors on my screen", "targeted"),
    ("scan the QR code", "recognize"),
])
def test_screen_modes_and_compound_routing(parser, phrase, mode):
    result = parser.parse(phrase)
    assert result.intent == IntentType.READ_SCREEN
    assert result.screen_mode == mode
    clauses = parser.split_chained_commands(f"open firefox and {phrase}")
    assert clauses == ["open firefox", phrase]


@pytest.mark.parametrize("phrase", ["open that link", "open the qr link", "open the link on my screen", "open that link in Chrome"])
def test_open_context_link_precedes_generic_navigation(parser, phrase):
    assert parser.parse(phrase).intent == IntentType.OPEN_CONTEXT_LINK


def test_redirect_preview_requires_explicit_subcommand(parser):
    assert parser.parse("check if https://bit.ly/test is safe").screen_mode is None
    result = parser.parse("check redirects for https://bit.ly/test")
    assert result.intent == IntentType.CHECK_LINK_SAFETY
    assert result.screen_mode == "redirects"


def test_persistent_reminder_intents_preserve_clock_and_label(parser):
    text = "Alexa, remind me at 17:30 to call Mom and Dad"
    parsed = parser.parse(text)
    assert parsed.intent == IntentType.REMINDER_SET
    assert parsed.query == "at 17:30 to call Mom and Dad"
    assert parser.split_chained_commands(text) == [text]
    assert parser.parse("what are my reminders?").intent == IntentType.REMINDER_LIST
    cancelled = parser.parse("cancel reminder #2")
    assert cancelled.intent == IntentType.REMINDER_CANCEL
    assert cancelled.query == "#2"


@pytest.mark.parametrize(("alias", "host"), [
    ("google meet", "meet.google.com"), ("gmail", "mail.google.com"), ("google calendar", "calendar.google.com"),
    ("google drive", "drive.google.com"), ("google docs", "docs.google.com"), ("google sheets", "sheets.google.com"),
    ("linkedin", "linkedin.com"), ("notion", "notion.so"), ("whatsapp", "web.whatsapp.com"),
    ("discord", "discord.com"), ("amazon", "amazon.com"), ("stackoverflow", "stackoverflow.com"),
    ("meet.google.com", "meet.google.com"),
])
def test_open_known_website_without_naming_chrome(parser, alias, host):
    parsed = parser.parse(f"open {alias}")
    assert (parsed.intent, parsed.query) == (IntentType.OPEN_IN_CHROME, host)


def test_meet_macro_reorders_after_and_preserves_combined_media_control(parser):
    assert parser.split_chained_commands(
        "Open google meet, paste copied code and join the meeting after turning off mic and cam"
    ) == ["Open google meet", "paste copied code", "turn off mic and cam", "join the meeting"]
    assert parser.split_chained_commands("join the meeting after turning off mic and cam") == [
        "turn off mic and cam", "join the meeting",
    ]
    assert parser.split_chained_commands("play after hours") == ["play after hours"]
    assert parser.split_chained_commands("type join the meeting after turning off mic and cam") == [
        "type join the meeting after turning off mic and cam",
    ]
    assert parser.parse("mute mic and camera").query == "both_off"
    assert parser.parse("join the meeting").intent == IntentType.MEET_CONTROL
    for phrase in ("paste copied code", "paste what I copied", "paste clipboard"):
        assert parser.parse(phrase).intent == IntentType.PASTE_COPIED


@pytest.mark.parametrize(("phrase", "intent"), [
    ("Alexa, don't listen to others", IntentType.SPEAKER_LOCK_ON),
    ("only listen to me", IntentType.SPEAKER_LOCK_ON),
    ("ignore other voices", IntentType.SPEAKER_LOCK_ON),
    ("you can listen to others now", IntentType.SPEAKER_LOCK_OFF),
    ("listen to everyone again", IntentType.SPEAKER_LOCK_OFF),
    ("stop overall", IntentType.STOP_LISTENING),
    ("stop listening overall", IntentType.STOP_LISTENING),
    ("alexa stop overall", IntentType.STOP_LISTENING),
    ("alexa turn on", IntentType.START_LISTENING),
    ("learn my voice", IntentType.UNKNOWN),
    ("enroll my voice", IntentType.UNKNOWN),
])
def test_speaker_lock_and_wake_pause_commands(parser, phrase, intent):
    assert parser.parse(phrase).intent == intent


def test_custom_wake_word_is_stripped_in_parse_and_chain():
    custom = IntentParser(wake_word="kestrel")
    assert custom.parse("Hey kestrel, system volume").intent == IntentType.SYSTEM_VOLUME
    assert custom.split_chained_commands("kestrel, pause, and mute") == ["pause", "mute"]


def test_set_a_reminder_saying_that_with_conjunction():
    from datetime import datetime, timezone
    from src.core.reminder_schedule import parse_reminder_schedule

    parser = IntentParser()
    phrase = "alexa, set a reminder for me for 5:00 pm today saying that I should do this and this"
    assert parser.split_chained_commands(phrase) == [phrase]
    parsed = parser.parse(phrase)
    assert parsed.intent == IntentType.REMINDER_SET

    now = datetime(2026, 12, 18, 9, 10, tzinfo=timezone.utc)
    label, due = parse_reminder_schedule(parsed.query, now)
    assert label == "I should do this and this"
    assert datetime.fromtimestamp(due, timezone.utc) == datetime(2026, 12, 18, 17, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(("phrase", "expected_query"), [
    ("set alarm for today 16 30 p.m", "for today 16 30 p.m"),
    ("said reminder for today's 1630", "for today's 1630"),
    ("set reminder for 4.30 pm saying call mom", "for 4.30 pm saying call mom"),
])
def test_reminder_accepts_whisper_variants_and_dotted_or_compact_times(parser, phrase, expected_query):
    from datetime import datetime, timezone
    from src.core.reminder_schedule import parse_reminder_time

    parsed = parser.parse(phrase)
    assert parsed.intent == IntentType.REMINDER_SET
    assert parsed.query == expected_query

    now = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)
    time_part = expected_query.split(" saying ", 1)[0]
    due = parse_reminder_time(time_part, now)
    assert datetime.fromtimestamp(due, timezone.utc) == datetime(2026, 12, 25, 16, 30, tzinfo=timezone.utc)
