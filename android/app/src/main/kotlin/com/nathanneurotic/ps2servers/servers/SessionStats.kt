package com.nathanneurotic.ps2servers.servers

/**
 * Per-console session counters, summarised once per session. A port of
 * launcher/session_stats.py and the same line, so the two read alike:
 *
 *   SESSION <service> client=<ip> seconds=<n> connections=<n> list=<n> open=<n>
 *           read=<n> bytes=<n> write=<n> close=<n> errors=<n> ended=<idle|evicted|stopped>
 *
 * Nothing is logged per request. A console's totals are printed when it has
 * been quiet for [idleSeconds], when a newer console pushes it out past
 * [maxClients], or when the server stops. Counts describe what the phone saw;
 * a read it served does not prove that the game ran.
 */
class SessionStats(
    private val service: String,
    private val maxClients: Int = MAX_CLIENTS,
    private val idleSeconds: Double = IDLE_SECONDS,
    private val clock: () -> Long = System::nanoTime,
    private val ticker: Boolean = true,
    private val emit: (String) -> Unit
) {
    enum class Kind { CONNECTIONS, LIST, OPEN, READ, BYTES, WRITE, CLOSE, ERRORS }

    private class Client(val first: Long) {
        var last = first
        val counts = LongArray(Kind.values().size)
    }

    private val lock = Any()
    // Access order: least recently seen first.
    private val clients = LinkedHashMap<String, Client>(16, 0.75f, true)
    private var expiry: Thread? = null
    private var stopped = false

    init {
        require(maxClients >= 1) { "maxClients must be at least 1" }
    }

    fun record(client: String, kind: Kind, count: Long = 1L) {
        var evicted: Pair<String, Client>? = null
        synchronized(lock) {
            if (stopped) return
            val now = clock()
            var entry = clients[client]
            if (entry == null) {
                if (clients.size >= maxClients) {
                    val oldest = clients.entries.iterator().next()
                    evicted = oldest.key to oldest.value
                    clients.remove(oldest.key)
                }
                entry = Client(now)
                clients[client] = entry
            }
            entry.last = now
            entry.counts[kind.ordinal] += count
            if (ticker && expiry == null) startTicker()
        }
        evicted?.let { emit(line(it.first, it.second, "evicted")) }
    }

    /** Mark a known console as still busy without counting anything. */
    fun touch(client: String): Boolean = synchronized(lock) {
        val entry = clients[client] ?: return false
        entry.last = clock()
        true
    }

    /** Summarise and forget every console idle for [idleSeconds]. */
    fun expire(): List<String> {
        val idleNanos = (idleSeconds * 1e9).toLong()
        val lines = ArrayList<String>()
        synchronized(lock) {
            val now = clock()
            val it = clients.entries.iterator()
            while (it.hasNext()) {
                val (name, entry) = it.next()
                if (now - entry.last < idleNanos) break // ordered by last seen
                lines.add(line(name, entry, "idle"))
                it.remove()
            }
        }
        lines.forEach(emit)
        return lines
    }

    /** Summarise every remaining console and stop counting. */
    fun stop(): List<String> {
        val lines = ArrayList<String>()
        val thread: Thread?
        synchronized(lock) {
            stopped = true
            for ((name, entry) in clients) lines.add(line(name, entry, "stopped"))
            clients.clear()
            thread = expiry
            expiry = null
        }
        thread?.interrupt()
        lines.forEach(emit)
        return lines
    }

    fun active(): Int = synchronized(lock) { clients.size }

    private fun startTicker() {
        expiry = Thread({
            try {
                while (true) {
                    Thread.sleep(TICK_MS)
                    expire()
                }
            } catch (_: InterruptedException) {
            }
        }, "ps2servers-session-$service").apply {
            isDaemon = true
            start()
        }
    }

    private fun line(client: String, entry: Client, ended: String): String {
        val fields = Kind.values().joinToString(" ") { "${it.name.lowercase()}=${entry.counts[it.ordinal]}" }
        val seconds = (entry.last - entry.first) / 1_000_000_000L
        return "SESSION $service client=$client seconds=$seconds $fields ended=$ended"
    }

    companion object {
        const val MAX_CLIENTS = 64
        const val IDLE_SECONDS = 60.0
        private const val TICK_MS = 10_000L
    }
}
