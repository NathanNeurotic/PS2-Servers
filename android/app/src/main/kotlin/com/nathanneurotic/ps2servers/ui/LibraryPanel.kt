package com.nathanneurotic.ps2servers.ui

import android.app.Activity
import android.text.Editable
import android.text.TextWatcher
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.content.ContextCompat
import com.nathanneurotic.ps2servers.R
import com.nathanneurotic.ps2servers.library.DiscIdentity
import com.nathanneurotic.ps2servers.library.GameLibrary
import com.nathanneurotic.ps2servers.library.LibraryGame
import com.nathanneurotic.ps2servers.vfs.VfsRoot
import java.util.Locale

/**
 * The Game Library card on the Storage page: scan, search, and tap a game to
 * read its disc ID. Read-only; nothing is saved.
 */
class LibraryPanel(private val activity: Activity, private val openGamesFolder: () -> VfsRoot) {
    private val search: EditText = activity.findViewById(R.id.editLibrarySearch)
    private val scan: Button = activity.findViewById(R.id.btnLibraryScan)
    private val status: TextView = activity.findViewById(R.id.textLibraryStatus)
    private val list: LinearLayout = activity.findViewById(R.id.listLibraryGames)

    private var games: List<LibraryGame> = emptyList()
    private var scanned: VfsRoot? = null // the folder [games] came from; taps read from it
    private val inspected = HashMap<String, DiscIdentity>()
    private var busy = false
    private var searchChanged = false // typed while busy; applied when the work ends

    fun bind() {
        scan.setOnClickListener { startScan() }
        search.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(s: Editable?) = render()
        })
    }

    private fun alive() = !activity.isFinishing && !activity.isDestroyed

    private fun startScan() {
        if (busy) return
        busy = true
        scan.isEnabled = false
        status.text = "Scanning…"
        Thread({
            val result = runCatching { openGamesFolder().let { it to GameLibrary.scan(it) } }
            activity.runOnUiThread {
                busy = false
                if (!alive()) return@runOnUiThread
                scan.isEnabled = true
                inspected.clear()
                scanned = result.getOrNull()?.first
                games = result.getOrNull()?.second.orEmpty()
                render() // also clears the rows of an earlier scan when this one failed
                result.exceptionOrNull()?.let { status.text = it.message ?: it.javaClass.simpleName }
            }
        }, "ps2servers-library-scan").apply { isDaemon = true }.start()
    }

    private fun render() {
        if (busy) {
            searchChanged = true
            return
        }
        searchChanged = false
        val shown = GameLibrary.filter(games, search.text?.toString().orEmpty())
        list.removeAllViews()
        for (game in shown.take(MAX_ROWS)) list.addView(row(game))
        status.text = when {
            games.isEmpty() -> "No games found in DVD/ or CD/."
            shown.size > MAX_ROWS -> "Showing $MAX_ROWS of ${shown.size} games. Search to narrow the list."
            else -> "${shown.size} of ${games.size} games."
        }
    }

    private fun row(game: LibraryGame): TextView = TextView(activity).apply {
        textSize = 13f
        setTextColor(ContextCompat.getColor(activity, R.color.ps2_text))
        setPadding(0, 14, 0, 14)
        text = describe(game)
        setOnClickListener { inspect(game, this) }
    }

    private fun describe(game: LibraryGame): String {
        val id = game.filenameId.ifEmpty { "no ID in name" }
        val first = "${game.title}\n${game.folder} · ${game.format} · ${sizeText(game.sizeBytes)} · $id"
        val found = inspected[game.relativePath] ?: return first
        val second = when (found.status) {
            "verified" -> if (game.filenameId.isNotEmpty() && game.filenameId != found.discId) {
                "Disc ID ${found.discId} (the file name says ${game.filenameId})"
            } else {
                "Disc ID ${found.discId}, read from the disc"
            }
            else -> "Disc ID not confirmed: ${found.detail}"
        }
        return "$first\n$second"
    }

    private fun inspect(game: LibraryGame, row: TextView) {
        val folder = scanned ?: return
        if (busy) return
        busy = true
        row.text = "${describe(game)}\nReading the disc…"
        Thread({
            val result = runCatching { GameLibrary.inspect(folder, game) }
                .getOrElse { DiscIdentity("unavailable", detail = it.message ?: it.javaClass.simpleName) }
            activity.runOnUiThread {
                busy = false
                if (!alive()) return@runOnUiThread
                inspected[game.relativePath] = result
                if (searchChanged) render() else row.text = describe(game)
            }
        }, "ps2servers-library-inspect").apply { isDaemon = true }.start()
    }

    private fun sizeText(bytes: Long): String = when {
        bytes >= 1L shl 30 -> String.format(Locale.US, "%.2f GB", bytes / (1L shl 30).toDouble())
        bytes >= 1L shl 20 -> String.format(Locale.US, "%.0f MB", bytes / (1L shl 20).toDouble())
        else -> String.format(Locale.US, "%d KB", (bytes + 1023) / 1024)
    }

    private companion object {
        const val MAX_ROWS = 200
    }
}
