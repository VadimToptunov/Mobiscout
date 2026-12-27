package com.mobiletest.recorder.actions

import com.google.gson.JsonElement
import com.google.gson.JsonObject
import java.io.File

/**
 * Reads a kit/generate summary (or a per-platform / per-app one) into what the result
 * notifications say. Pure — no IDE — so the wording and the engine-contract tolerance are
 * unit-tested.
 *
 * Every key read here beyond the original counts is optional: an engine older than the
 * plugin sends none of `readme`, `primary_test`, `stop_reason`, `defects` (as a list) or
 * `defects_file`, and the notification then reads exactly as it did before them.
 */
internal object KitReport {

    /** Stop reasons where the crawl ran out of budget, not out of app — a bigger budget can find more. */
    private val BUDGET_STOPS = setOf("step_budget", "time_budget", "novelty_plateau")

    /** The engine's default wall clock for an IDE crawl (daemon _DEFAULT_KIT_MAX_SECONDS). */
    const val DEFAULT_MAX_SECONDS = 600

    fun string(summary: JsonObject?, key: String): String? =
        summary?.get(key)?.takeIf { it.isJsonPrimitive }?.asString?.takeIf { it.isNotBlank() }

    fun int(summary: JsonObject?, key: String): Int =
        summary?.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asInt ?: 0

    /** How many tests each target of the kit holds (`tests`); empty from an engine that does not
     *  send it, or a kit with no target written. */
    private fun testsPerTarget(summary: JsonObject?): List<Pair<String, Int>> =
        summary?.get("tests")?.takeIf { it.isJsonObject }?.asJsonObject?.entrySet()
            ?.mapNotNull { (target, n) -> n.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.let { target to it.asInt } }
            .orEmpty()

    /** The kit's tests as its README counts them: "6 test case(s)", or one count per target when
     *  they differ ("4 test case(s) in python_pytest, 7 in maestro"). Not `cases`: a Page-Object
     *  kit merges the crawl's cases per page, so that number is not what it holds — it is used
     *  only from an engine that sends no `tests`. */
    fun testsText(summary: JsonObject?): String {
        val perTarget = testsPerTarget(summary)
        if (perTarget.isEmpty()) return "${int(summary, "cases")} test case(s)"
        perTarget.map { it.second }.distinct().singleOrNull()?.let { return "$it test case(s)" }
        val (target, n) = perTarget.first()
        return "$n test case(s) in $target" + perTarget.drop(1).joinToString("") { ", ${it.second} in ${it.first}" }
    }

    /** The most tests any target of the kit holds (`cases` from an engine without `tests`). */
    fun testCount(summary: JsonObject?): Int = testsPerTarget(summary).maxOfOrNull { it.second } ?: int(summary, "cases")

    /** Set only when the crawl stopped on a device failure or a cancel: the counts are how far
     *  it got, not the app's shape. */
    fun endedEarly(summary: JsonObject?): String? = string(summary, "ended_early")

    /** Why the crawl stopped, as a sentence — or null when the engine didn't say, or when
     *  [endedEarly] already explains it (device_error, cancelled). */
    fun stopReasonText(summary: JsonObject?, maxSteps: Int?): String? {
        val screens = int(summary, "screens")
        return when (string(summary, "stop_reason")) {
            "explored" -> "Explored everything reachable."
            "explored_with_gaps" -> "Explored $screens screen(s), but not everything — the kit README lists " +
                "what was not reached and why."
            "step_budget" -> "Stopped at the ${maxSteps?.let { "$it-step" } ?: "step"} budget after $screens " +
                "screen(s) — more of the app is likely unexplored."
            "time_budget" -> "Stopped at the time budget after $screens screen(s) — more of the app is likely unexplored."
            "novelty_plateau" -> "Stopped after many steps found no new screen ($screens screen(s) mapped)."
            else -> null
        }
    }

    /** True when the crawl stopped on a budget (not a device error, cancel, or a finished map). */
    fun canCrawlDeeper(summary: JsonObject?): Boolean =
        endedEarly(summary) == null && string(summary, "stop_reason") in BUDGET_STOPS

    /** [params] for a deeper re-run: twice the steps, and — when the clock was what stopped it —
     *  twice the time, so the bigger step budget isn't cut short by the same wall clock. */
    fun deeperParams(params: Map<String, Any>, stopReason: String?): Map<String, Any> {
        val out = LinkedHashMap(params)
        out["max_steps"] = maxSteps(params) * 2
        if (stopReason == "time_budget") {
            out["max_seconds"] = maxSeconds(params) * 2
        }
        return out
    }

    fun maxSteps(params: Map<String, Any>): Int = (params["max_steps"] as? Number)?.toInt() ?: 40

    /** The crawl's wall-clock budget: its max_seconds, or the engine's default when unset. */
    fun maxSeconds(params: Map<String, Any>): Int = (params["max_seconds"] as? Number)?.toInt() ?: DEFAULT_MAX_SECONDS

    /** Slack over the crawl budget for what a kit run adds on top of the crawl: driver/Appium
     *  setup, login seeding, codegen, scaffold and file writes. */
    private const val RPC_SLACK_SECONDS = 20 * 60L

    /**
     * How long to wait for a crawl job's answer: the crawl budget plus [RPC_SLACK_SECONDS].
     * Derived from the run, not fixed — "Crawl deeper" doubles max_seconds on a time-budget
     * stop, and a fixed wait would fail a deeper run that is still legitimately crawling.
     * [sequential]: the configs may crawl one after another (generateMany runs configs that
     * share a device in turn), so their budgets add up; otherwise they crawl at once.
     */
    fun crawlRpcTimeoutMs(configs: List<Map<String, Any>>, sequential: Boolean): Long {
        val budgets = configs.map { maxSeconds(it).toLong() }
        val crawl = (if (sequential) budgets.sum() else budgets.maxOrNull()) ?: DEFAULT_MAX_SECONDS.toLong()
        return (crawl + RPC_SLACK_SECONDS) * 1_000
    }

    /** One defect the crawl tied to a tap (contract: kind, screen, control, evidence, test_file,
     *  test_name; crash_file when the engine kept a crash log for it). */
    data class Defect(
        val kind: String,
        val screen: String,
        val control: String,
        val evidence: String,
        val testFile: String?,
        val testName: String?,
        val crashFile: String?,
    ) {
        /** "crash on Checkout: tapping Pay" */
        fun headline(): String = buildString {
            append(kind.ifBlank { "defect" })
            if (screen.isNotBlank()) append(" on $screen")
            if (control.isNotBlank()) append(": tapping $control")
        }
    }

    /** The defects, when the engine lists them; empty for an engine that sends only a count. */
    fun defects(summary: JsonObject?): List<Defect> {
        val list = summary?.get("defects")?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        return list.filter { it.isJsonObject }.map { it.asJsonObject }.map { d ->
            Defect(
                kind = string(d, "kind").orEmpty(),
                screen = string(d, "screen").orEmpty(),
                control = string(d, "control").orEmpty(),
                evidence = string(d, "evidence").orEmpty(),
                testFile = string(d, "test_file"),
                testName = string(d, "test_name"),
                crashFile = string(d, "crash_file"),
            )
        }
    }

    /** How many defects: the list's size, or the bare count an older engine sends. */
    fun defectCount(summary: JsonObject?): Int {
        val el: JsonElement = summary?.get("defects") ?: return 0
        return when {
            el.isJsonArray -> el.asJsonArray.size()
            el.isJsonPrimitive && el.asJsonPrimitive.isNumber -> el.asInt
            else -> 0
        }
    }

    /** A path the engine reported, made absolute against the kit dir if it isn't already. */
    fun resolve(path: String?, outputDir: String?): File? {
        if (path.isNullOrBlank()) return null
        val f = File(path)
        return if (f.isAbsolute || outputDir.isNullOrBlank()) f else File(outputDir, path)
    }

    /**
     * The defect list(s) to offer, each with its action label: the engine's `defects_file`, else
     * the kit's defects.md, else — a cross-platform kit from an engine without `defects_file`,
     * whose defects.md is written only per platform — each platforms/<p>/defects.md, named by
     * platform when there is more than one. Empty when none exists.
     */
    fun defectLists(summary: JsonObject?, kitDir: String?): List<Pair<String, File>> {
        val single = resolve(string(summary, "defects_file"), kitDir)?.takeIf { it.isFile }
            ?: kitDir?.let { File(it, "defects.md") }?.takeIf { it.isFile }
        if (single != null) return listOf("Open all" to single)
        val perPlatform = kitDir?.let { File(it, "platforms").listFiles() }.orEmpty()
            .filter { it.isDirectory }
            .sortedBy { it.name }
            .mapNotNull { dir -> File(dir, "defects.md").takeIf { it.isFile }?.let { dir.name to it } }
        if (perPlatform.size == 1) return listOf("Open all" to perPlatform.single().second)
        return perPlatform.map { (platform, file) -> "Open ${PLATFORM_NAMES[platform] ?: platform} defects" to file }
    }

    private val PLATFORM_NAMES = mapOf("android" to "Android", "ios" to "iOS")

    /** "• Android — 12 screen(s), 30 test case(s)" plus why it stopped: "stopped early: <reason>"
     *  for a partial crawl, else the stop reason when the engine gave one. */
    fun platformLine(name: String, summary: JsonObject?, maxSteps: Int?): String {
        val error = string(summary, "error")
        if (error != null) return "• $name — failed: $error"
        val counts = buildString {
            append("${int(summary, "screens")} screen(s)")
            if (summary?.has("tests") == true || summary?.has("cases") == true) append(", ${testsText(summary)}")
        }
        val why = endedEarly(summary)?.let { " — stopped early: $it" }
            ?: stopReasonText(summary, maxSteps)?.let { " — $it" }
            ?: ""
        return "• $name — $counts$why"
    }

    /** Ask for a Marketplace review now? Once ever, from the 2nd good kit on, and never beside
     *  an upsell or after a partial run (a user who just hit a wall won't rate it kindly). */
    fun shouldAskForReview(successfulKits: Int, alreadyAsked: Boolean, upsellShown: Boolean, partial: Boolean): Boolean =
        !alreadyAsked && !upsellShown && !partial && successfulKits >= 2

    /** The Marketplace reviews page from the Marketplace API's plugin record (its `link` is
     *  "/plugin/<id>-<slug>"), or null when the record has none. */
    fun reviewsUrl(pluginRecord: JsonObject?): String? {
        val link = string(pluginRecord, "link")?.takeIf { it.startsWith("/plugin/") } ?: return null
        return "https://plugins.jetbrains.com$link/reviews"
    }
}
