package com.mobiletest.recorder.services

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File

/**
 * Each engine start truncates its log, and Restart / Retry is the natural first click after a
 * crash — so without the rotation "Show engine log" opened the NEW engine's log and the crash
 * trace was gone.
 */
class EngineLogTest {

    @Test
    fun `a start keeps the last engine's log aside instead of losing it`(@TempDir dir: File) {
        File(dir, EngineLog.NAME).writeText("Traceback: the crash")
        val before = EngineLog.generation
        EngineLog.rotate(dir)
        assertEquals("Traceback: the crash", File(dir, EngineLog.PREVIOUS_NAME).readText())
        assertFalse(File(dir, EngineLog.NAME).exists())
        assertEquals(before + 1, EngineLog.generation)
    }

    @Test
    fun `the first start has nothing to keep and does not count as a restart`(@TempDir dir: File) {
        val before = EngineLog.generation
        EngineLog.rotate(dir)
        assertEquals(before, EngineLog.generation)
    }

    @Test
    fun `show engine log opens the log of the engine the failure was about`(@TempDir dir: File) {
        val current = File(dir, EngineLog.NAME)
        val previous = File(dir, EngineLog.PREVIOUS_NAME)
        assertEquals(current, EngineLog.forGeneration(dir, captured = 3, current = 3), "no restart since")
        assertEquals(previous, EngineLog.forGeneration(dir, captured = 3, current = 4), "one Restart/Retry since")
        assertEquals(current, EngineLog.forGeneration(dir, captured = 3, current = 6), "that log is long gone")
    }
}
