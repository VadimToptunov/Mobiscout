package com.mobiletest.recorder.actions

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.io.File

/**
 * How a kit summary becomes the result notification. The engine adds `readme`,
 * `primary_test`, `stop_reason`, `defects` (as a list) and `defects_file` in its own PR, so
 * every case here also pins the other side: an engine without them must read as before.
 */
class KitReportTest {

    private fun summary(json: String): JsonObject = JsonParser.parseString(json).asJsonObject

    // --- stop reason -------------------------------------------------------------------

    @Test
    fun `a step-budget stop says more of the app is likely unexplored`() {
        val s = summary("""{"screens": 12, "stop_reason": "step_budget"}""")
        assertEquals(
            "Stopped at the 40-step budget after 12 screen(s) — more of the app is likely unexplored.",
            KitReport.stopReasonText(s, 40),
        )
        assertTrue(KitReport.canCrawlDeeper(s))
    }

    @Test
    fun `a finished crawl says so and offers nothing deeper`() {
        val s = summary("""{"screens": 6, "stop_reason": "explored"}""")
        assertEquals("Explored everything reachable.", KitReport.stopReasonText(s, 40))
        assertFalse(KitReport.canCrawlDeeper(s))
    }

    @Test
    fun `time and plateau stops can crawl deeper, device errors and cancels cannot`() {
        assertTrue(KitReport.canCrawlDeeper(summary("""{"stop_reason": "time_budget"}""")))
        assertTrue(KitReport.canCrawlDeeper(summary("""{"stop_reason": "novelty_plateau"}""")))
        assertFalse(KitReport.canCrawlDeeper(summary("""{"stop_reason": "device_error", "ended_early": "adb went away"}""")))
        assertFalse(KitReport.canCrawlDeeper(summary("""{"stop_reason": "cancelled", "ended_early": "cancelled by the user"}""")))
    }

    @Test
    fun `ended_early already explains device errors and cancels`() {
        // Its text is shown as "Why it stopped"; a second sentence would only repeat it.
        assertNull(KitReport.stopReasonText(summary("""{"stop_reason": "device_error"}"""), 40))
        assertNull(KitReport.stopReasonText(summary("""{"stop_reason": "cancelled"}"""), 40))
    }

    @Test
    fun `an engine without stop_reason reads as before`() {
        val s = summary("""{"screens": 6, "cases": 20, "defects": 0}""")
        assertNull(KitReport.stopReasonText(s, 40))
        assertFalse(KitReport.canCrawlDeeper(s))
    }

    @Test
    fun `crawl deeper doubles the steps, and the clock only when the clock stopped it`() {
        val params = mapOf<String, Any>("package" to "com.app", "max_steps" to 40)
        assertEquals(80, KitReport.deeperParams(params, "step_budget")["max_steps"])
        assertNull(KitReport.deeperParams(params, "step_budget")["max_seconds"])
        val timed = KitReport.deeperParams(params, "time_budget")
        assertEquals(80, timed["max_steps"])
        assertEquals(KitReport.DEFAULT_MAX_SECONDS * 2, timed["max_seconds"])
        assertEquals("com.app", timed["package"])
        assertEquals(40, params["max_steps"], "the original run is left untouched for Retry")
    }

    // --- defects -----------------------------------------------------------------------

    @Test
    fun `defects listed by the engine are read with their test`() {
        val s = summary(
            """{"defects": [{"kind": "crash", "screen": "Checkout", "control": "Pay", "evidence": "FATAL EXCEPTION",
                "test_file": "python_pytest/tests/test_checkout.py", "test_name": "test_pay_crashes"}],
                "defects_file": "/kit/defects.json"}""",
        )
        val defects = KitReport.defects(s)
        assertEquals(1, KitReport.defectCount(s))
        assertEquals("crash on Checkout: tapping Pay", defects.single().headline())
        assertEquals("test_pay_crashes", defects.single().testName)
        assertNull(defects.single().crashFile)
    }

    @Test
    fun `an engine that sends only a defect count still counts`() {
        val s = summary("""{"defects": 3}""")
        assertEquals(3, KitReport.defectCount(s))
        assertEquals(emptyList<KitReport.Defect>(), KitReport.defects(s))
    }

    @Test
    fun `no defects key means no defects`() {
        assertEquals(0, KitReport.defectCount(summary("""{"screens": 2}""")))
    }

    // --- paths, lines ------------------------------------------------------------------

    @Test
    fun `a relative path is resolved against the kit, an absolute one kept`() {
        assertEquals(File("/kit", "README.md"), KitReport.resolve("README.md", "/kit"))
        assertEquals(File("/abs/README.md"), KitReport.resolve("/abs/README.md", "/kit"))
        assertNull(KitReport.resolve(null, "/kit"))
        assertNull(KitReport.resolve("", "/kit"))
    }

    @Test
    fun `a platform that stopped early says why in its own line`() {
        val line = KitReport.platformLine("iOS", summary("""{"screens": 3, "ended_early": "simulator crashed"}"""), 40)
        assertEquals("• iOS — 3 screen(s) — stopped early: simulator crashed", line)
    }

    @Test
    fun `a platform line carries the stop reason and a failure its error`() {
        assertEquals(
            "• com.a — 5 screen(s), 9 case(s) — Explored everything reachable.",
            KitReport.platformLine("com.a", summary("""{"screens": 5, "cases": 9, "stop_reason": "explored"}"""), 40),
        )
        assertEquals(
            "• com.b — failed: no device",
            KitReport.platformLine("com.b", summary("""{"error": "no device", "screens": 0}"""), 40),
        )
        assertEquals("• Android — 0 screen(s)", KitReport.platformLine("Android", null, 40))
    }

    // --- review prompt -----------------------------------------------------------------

    @Test
    fun `the review prompt waits for the second good kit and asks once`() {
        assertFalse(KitReport.shouldAskForReview(1, alreadyAsked = false, upsellShown = false, partial = false))
        assertTrue(KitReport.shouldAskForReview(2, alreadyAsked = false, upsellShown = false, partial = false))
        assertFalse(KitReport.shouldAskForReview(3, alreadyAsked = true, upsellShown = false, partial = false))
    }

    @Test
    fun `the review prompt never rides with an upsell or a partial run`() {
        assertFalse(KitReport.shouldAskForReview(2, alreadyAsked = false, upsellShown = true, partial = false))
        assertFalse(KitReport.shouldAskForReview(2, alreadyAsked = false, upsellShown = false, partial = true))
    }

    @Test
    fun `the reviews url comes from the Marketplace plugin record`() {
        // The shape the Marketplace API returns for a listed plugin (its `link` field).
        assertEquals(
            "https://plugins.jetbrains.com/plugin/6954-kotlin/reviews",
            KitReport.reviewsUrl(summary("""{"id": 6954, "link": "/plugin/6954-kotlin", "xmlId": "org.jetbrains.kotlin"}""")),
        )
        assertNull(KitReport.reviewsUrl(summary("""{"statusCode": 404, "message": "Can't find Plugin"}""")))
        assertNull(KitReport.reviewsUrl(null))
    }
}
