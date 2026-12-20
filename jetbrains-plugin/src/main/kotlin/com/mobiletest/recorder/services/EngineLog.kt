package com.mobiletest.recorder.services

import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption

/**
 * The engine's stderr log, kept across one restart.
 *
 * Each engine start truncates its log (ProcessBuilder.Redirect.to), and the natural reaction to
 * a crash or a failed run is Restart or Retry — which starts a new engine. So every start first
 * moves the last engine's log aside, and a "Show engine log" offered on a failure remembers
 * which engine it was about ([generation]): after one restart it opens the moved-aside log,
 * where that failure's cause still is. Pure (a directory in, files out) so it is unit-tested.
 */
internal object EngineLog {
    const val NAME = "mobiscout-daemon.log"
    const val PREVIOUS_NAME = "mobiscout-daemon.prev.log"

    /** Bumped each time a log is moved aside — i.e. once per engine start that had a predecessor. */
    @Volatile
    var generation = 0
        private set

    /** Before an engine start: move the last engine's log in [dir] to [PREVIOUS_NAME]. Best-effort —
     *  if the move fails (a file lock on Windows) the new engine just overwrites it, as before. */
    @Synchronized
    fun rotate(dir: File) {
        val current = File(dir, NAME)
        if (!current.exists()) return
        try {
            Files.move(current.toPath(), File(dir, PREVIOUS_NAME).toPath(), StandardCopyOption.REPLACE_EXISTING)
            generation++
        } catch (_: Exception) {
        }
    }

    /** The log of the engine that was current at [captured]: the live log if no engine has
     *  started since, the previous one after exactly one restart. (After more, that engine's log
     *  is gone; the live one is the best there is.) */
    fun forGeneration(dir: File, captured: Int, current: Int = generation): File =
        if (current == captured + 1) File(dir, PREVIOUS_NAME) else File(dir, NAME)
}
