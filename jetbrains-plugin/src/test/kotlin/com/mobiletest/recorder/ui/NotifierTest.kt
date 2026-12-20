package com.mobiletest.recorder.ui

import com.mobiletest.recorder.rpc.JsonRpcException
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.io.IOException

/**
 * What a failure says to the user. Every one of these inputs is a message the plugin really
 * produced in a balloon before: the transport prefix, a raw millisecond timeout, and "daemon"
 * — a word for a process the user never installed.
 */
class NotifierTest {

    @Test
    fun `the JSON-RPC prefix is stripped from an engine error`() {
        val ex = JsonRpcException(-32603, "Appium isn't reachable at http://127.0.0.1:4723")
        assertEquals("Appium isn't reachable at http://127.0.0.1:4723", Notifier.userMessage(ex))
    }

    @Test
    fun `the prefix is stripped where another message wraps it`() {
        val ex = IllegalStateException("Install failed: JSON-RPC Error (-32000): INSTALL_FAILED_VERSION_DOWNGRADE")
        assertEquals("Install failed: INSTALL_FAILED_VERSION_DOWNGRADE", Notifier.userMessage(ex))
    }

    @Test
    fun `a crawl timeout reads in minutes and names the engine`() {
        // JsonRpcClient's exact text for the 30-minute kit/generate backstop.
        val ex = IOException("No response from daemon for 'kit/generate' within 1800000ms")
        assertEquals("No response from the engine for 'kit/generate' within 30 minutes", Notifier.userMessage(ex))
    }

    @Test
    fun `a short timeout reads in seconds`() {
        val ex = IOException("No response from daemon for 'health/check' within 15000ms")
        assertEquals("No response from the engine for 'health/check' within 15 seconds", Notifier.userMessage(ex))
    }

    @Test
    fun `a dead connection says the engine stopped`() {
        val expected = "The Mobiscout engine stopped while working on this. Restart it and try again."
        // The reader thread's error for in-flight calls, and send()'s for a call after it died.
        assertEquals(expected, Notifier.userMessage(JsonRpcException(-1, "daemon connection closed")))
        assertEquals(expected, Notifier.userMessage(IOException("Daemon connection is closed; cannot call 'device/list'.")))
    }

    @Test
    fun `adb's own daemon is not renamed to the engine`() {
        // adb stderr the engine passes through as an install failure's detail: the adb server
        // is the problem here, and blaming the Mobiscout engine would send the user the wrong way.
        val adb = "Install failed: * daemon not running; starting now at tcp:5037\nadb: error: cannot connect to daemon"
        assertEquals(adb, Notifier.userMessage(IllegalStateException(adb)))
    }

    @Test
    fun `an engine-side millisecond duration is left as the engine wrote it`() {
        val ex = JsonRpcException(-32603, "element did not appear within 500ms")
        assertEquals("element did not appear within 500ms", Notifier.userMessage(ex))
    }

    @Test
    fun `a third-party closed connection is not reported as the engine stopping`() {
        val ex = IllegalStateException("Install failed: usbmuxd daemon connection closed by peer")
        assertEquals("Install failed: usbmuxd daemon connection closed by peer", Notifier.userMessage(ex))
    }

    @Test
    fun `an engine that dies while starting says so, not the transport text`() {
        // The reader fails the in-flight health/check with this when the engine exits at start-up.
        assertEquals(
            "The engine exited while starting — see the engine log.",
            Notifier.engineStartFailure(JsonRpcException(-1, "daemon connection closed")),
        )
    }

    @Test
    fun `a wedged engine's start failure reads as plain words`() {
        val ex = IOException("No response from daemon for 'health/check' within 15000ms")
        assertEquals("No response from the engine for 'health/check' within 15 seconds", Notifier.engineStartFailure(ex))
    }

    @Test
    fun `an engine error that arrives as text is cleaned the same way`() {
        assertEquals("No module named appium", Notifier.userMessage("JSON-RPC Error (-32603): No module named appium"))
    }

    @Test
    fun `an error with no message still says something`() {
        assertEquals("Unexpected error (NullPointerException).", Notifier.userMessage(NullPointerException()))
    }

    @Test
    fun `durations round to the nearest unit`() {
        assertEquals("1 minute", Notifier.humanDuration(60_000))
        assertEquals("10 minutes", Notifier.humanDuration(600_000))
        assertEquals("1 second", Notifier.humanDuration(200))
        assertEquals("10 seconds", Notifier.humanDuration(10_000))
    }
}
