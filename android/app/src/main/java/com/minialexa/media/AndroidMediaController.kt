package com.minialexa.media

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.media.MediaMetadata
import android.media.session.MediaSessionManager
import android.provider.MediaStore
import android.service.notification.NotificationListenerService
import com.minialexa.bridge.AlexaRuntime

class SessionListener : NotificationListenerService()

class AndroidMediaController(private val runtime: AlexaRuntime) {
    fun handle(action: String, query: String): Pair<Boolean, String> {
        val context = runtime.context
        if (action in setOf("SEARCH_AND_PLAY", "PLAY_ARTIST", "PLAY_PLAYLIST", "PLAY_RANDOM_MUSIC")) {
            val term = query.ifBlank { "music" }
            val intent = Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).setPackage("com.spotify.music")
                .putExtra(android.app.SearchManager.QUERY, term)
            val fallbackUri = android.net.Uri.parse("spotify:search:${android.net.Uri.encode(term)}")
            val viewIntent = Intent(Intent.ACTION_VIEW, fallbackUri).setPackage("com.spotify.music")
            val accepted = runtime.open(intent, "Open Spotify for the requested music") ||
                runtime.open(viewIntent, "Open Spotify for the requested music")
            return accepted to if (accepted) "Requested music in Spotify." else "Spotify is unavailable."
        }
        val manager = context.getSystemService(MediaSessionManager::class.java)
        val sessions = runCatching { manager.getActiveSessions(ComponentName(context, SessionListener::class.java)) }.getOrNull()
            ?: return false to "Enable Kestrel Desk media access in Android notification access settings."
        val session = sessions.firstOrNull { it.packageName == "com.spotify.music" } ?: sessions.firstOrNull()
            ?: return false to "There is no active media session."
        val controls = session.transportControls
        when (action) {
            "PLAY" -> controls.play()
            "PAUSE" -> controls.pause()
            "PLAY_PAUSE" -> if (session.playbackState?.state == android.media.session.PlaybackState.STATE_PLAYING) controls.pause() else controls.play()
            "NEXT", "NEXT_VIDEO", "PLAY_SOMETHING_ELSE" -> controls.skipToNext()
            "PREVIOUS", "PREVIOUS_VIDEO" -> controls.skipToPrevious()
            "WHAT_IS_PLAYING" -> {
                val title = session.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE)
                    ?: return false to "The media session did not report a title."
                return true to "Now playing $title."
            }
            else -> return false to "This media action is unavailable on Android."
        }
        return true to "Media command sent."
    }
}
