package com.mobiletest.recorder.actions

import com.intellij.ide.actions.RevealFileAction
import com.intellij.notification.NotificationAction
import com.intellij.notification.NotificationType
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.ex.ActionUtil
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.progress.ProgressIndicator
import com.intellij.openapi.progress.ProgressManager
import com.intellij.openapi.progress.Task
import com.intellij.openapi.project.Project
import com.intellij.notification.NotificationGroupManager
import com.google.gson.JsonObject
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.settings.MTRSettings
import com.mobiletest.recorder.ui.GenerateKitDialog
import com.mobiletest.recorder.ui.Notifier
import java.io.File

/**
 * "Generate Test Kit" — opens a parameter form, then runs the engine's
 * parameterized `kit/generate` over the daemon: crawls the app you described and
 * writes the inventory, interaction graph, tests (in your language) and — for a
 * new project — a runnable scaffold. Not a magic button; you configure it.
 */
class GenerateKitAction : AnAction() {

    init {
        // Text beside the icon in the tool-window toolbar: icon-only, it sat next to Start/Stop
        // Engine and read as one of them. Menus show the text anyway.
        templatePresentation.putClientProperty(ActionUtil.SHOW_TEXT_IN_TOOLBAR, true)
    }

    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val daemonService = ApplicationManager.getApplication().getService(MTRDaemonService::class.java)
        if (daemonService.getClient() != null) {
            openDialogAndRun(project, daemonService) // engine already up
            return
        }
        // First use: start the engine (which may download an ~85 MB binary) OFF the EDT
        // with a progress indicator, then open the dialog — instead of freezing the IDE.
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Starting the Mobiscout engine", false) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                indicator.text = "Preparing the engine (first run may download it)…"
                daemonService.start()
            }

            override fun onFinished() {
                ApplicationManager.getApplication().invokeLater {
                    if (daemonService.getClient() != null) {
                        openDialogAndRun(project, daemonService)
                    } else {
                        Notifier.error(project, "Couldn't start the engine", "Check your internet connection and try again.")
                    }
                }
            }
        })
    }

    private fun openDialogAndRun(project: Project, daemonService: MTRDaemonService) {
        val dialog = GenerateKitDialog(project)
        if (!dialog.showAndGet()) return
        val params = HashMap(dialog.params()) // mutable: auto-degradation may inject the booted device

        // One-click orchestration hints (install → crawl → cleanup), collected once
        // on the EDT before the background task — install a build first, then
        // optionally uninstall the app when the crawl finishes.
        val buildPath = dialog.buildPathToInstall()
        val uninstallAfter = dialog.uninstallAfter()
        val deviceId = dialog.deviceId()
        val appPackage = dialog.appPackage()
        val platform = dialog.platform()

        if (buildPath.isNotEmpty() && deviceId.isEmpty()) {
            Notifier.error(
                project,
                "Install build",
                "Set the Device UDID (Appium) to install the build on — install needs a target device.",
            )
            return
        }

        // Android + iOS: crawl both and write ONE suite that runs on either platform.
        val crossConfigs = dialog.crossPlatformConfigs()
        if (crossConfigs.size == 2) {
            generateCrossPlatform(project, daemonService, crossConfigs)
            return
        }

        // Multi-app: "generate all detected apps" builds one config per app (each on its
        // own device) and generates them in parallel via kit/generateMany.
        val multiConfigs = dialog.multiAppConfigs()
        if (multiConfigs.isNotEmpty()) {
            generateMany(project, daemonService, multiConfigs)
            return
        }

        // Cancellable: the engine runs the crawl as a background job and keeps answering, so
        // Cancel reaches it (kit/cancel) and the crawl stops at its next step — the result is
        // the kit built from what was explored, reported as partial (see runCrawlJob).
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Generating test kit", true) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                // The indicator text tracks the phases this action drives (boot, install,
                // crawl). It cannot follow the crawl screen by screen: the engine emits no
                // per-screen notification — its only server-initiated message is the device
                // log stream — so there is nothing to mirror while kit/generate runs.
                try {
                    // 0. Auto-degrade: make sure a device is available before crawling. If
                    //    none is running for this platform, boot a candidate (an AVD, or a
                    //    shut-down simulator) instead of failing on an empty crawl.
                    val device = ensureDevice(daemonService, platform, deviceId, indicator)
                    // Cancelled while booting: nothing is on the device yet, so just stop.
                    if (indicator.isCanceled) return
                    params["udid"] = device

                    // 1. Install the build on the device, if one was given. Fail the
                    //    whole run on an install failure — there is nothing to crawl.
                    if (buildPath.isNotEmpty()) {
                        indicator.text = "Installing $buildPath on $device…"
                        val install = daemonService.installApp(platform, device, buildPath)
                        val ok = install?.get("ok")?.asBoolean ?: false
                        if (!ok) {
                            val detail = install?.get("detail")?.asString ?: "No response from the daemon."
                            throw IllegalStateException("Install failed: $detail")
                        }
                    }

                    // Cancelled while installing: stop before starting a crawl — but still honour
                    // "uninstall after" for the build this run put on the device, and say so.
                    if (indicator.isCanceled) {
                        if (buildPath.isEmpty() || !uninstallAfter || appPackage.isEmpty()) return
                        indicator.text = "Uninstalling $appPackage from $device…"
                        val uninstall = try {
                            daemonService.uninstallApp(platform, device, appPackage)
                        } catch (ex: Exception) {
                            null
                        }
                        val note = if (uninstall?.get("ok")?.asBoolean == true) {
                            "Uninstalled $appPackage."
                        } else {
                            "Uninstall failed: ${uninstall?.get("detail")?.asString ?: "no response"}"
                        }
                        ApplicationManager.getApplication().invokeLater {
                            Notifier.info(project, "Generation cancelled", "Cancelled before the crawl started. $note")
                        }
                        return
                    }

                    // 2. Crawl and generate.
                    indicator.text = "Crawling ${params["package"]} and generating tests…"
                    val result = runCrawlJob(daemonService, indicator, "kit/generate", params)

                    val screens = result.get("screens")?.asInt ?: 0
                    val cases = result.get("cases")?.asInt ?: 0
                    val output = result.get("output")?.asString ?: params["output"]
                    val scaffolded = result.get("scaffolded")?.let { if (it.isJsonNull) null else it.asString }
                    val extra = if (scaffolded != null) " · runnable $scaffolded project" else ""
                    // A crash the app dropped mid-crawl is captured into crashes/ —
                    // surface it, it's usually the most valuable thing a crawl finds.
                    val crashes = result.get("crashes")?.asInt ?: 0
                    val crashNote = if (crashes > 0) " · ⚠️ $crashes crash(es) → crashes/" else ""
                    // Defects the crawl tied to a tap: each became a test marked `defect` that
                    // fails until the bug is fixed.
                    val defects = result.get("defects")?.asInt ?: 0
                    val defectNote = if (defects > 0) " · 🐞 $defects defect test(s) → defects.md" else ""
                    // Nothing is left out silently: scenarios that could not be built (each a
                    // skipped test with its reason) and targets whose generation failed.
                    val notGenerated = result.get("not_generated")?.asInt ?: 0
                    val failedTargets = result.getAsJsonObject("errors")?.keySet()?.size ?: 0
                    val gapNote = buildString {
                        if (notGenerated > 0) append(" · ⚠️ $notGenerated not generated")
                        if (failedTargets > 0) append(" · ❌ $failedTargets target(s) failed")
                        if (notGenerated > 0 || failedTargets > 0) append(" → generation-report.md")
                    }
                    // Set only when the crawl stopped on a device failure: the counts below
                    // are how far it got, not the app's real shape, so this must not be
                    // reported as a finished kit.
                    val endedEarly = result.get("ended_early")?.let { if (it.isJsonNull) null else it.asString }

                    // 3. Cleanup: uninstall the app if asked. Best-effort — a crawl
                    //    that succeeded should still be reported, so note but don't fail.
                    var cleanupNote = ""
                    if (uninstallAfter && appPackage.isNotEmpty() && device.isNotEmpty()) {
                        indicator.text = "Uninstalling $appPackage from $device…"
                        val uninstall = try {
                            daemonService.uninstallApp(platform, device, appPackage)
                        } catch (ex: Exception) {
                            null
                        }
                        val ok = uninstall?.get("ok")?.asBoolean ?: false
                        cleanupNote = if (ok) {
                            "\nUninstalled $appPackage."
                        } else {
                            val detail = uninstall?.get("detail")?.asString ?: "no response"
                            "\nUninstall failed: $detail"
                        }
                    }

                    // Show the active tier, and upsell when the free-tier quota
                    // actually clipped this kit. On the open-core engine the tier
                    // is unlimited, so this adds nothing.
                    val tierNote = tierNote(daemonService, screens, cases)

                    ApplicationManager.getApplication().invokeLater {
                        if (screens == 0) {
                            // 0 screens means the crawl never reached the app — a failure,
                            // not a success. Say so, with the usual causes.
                            Notifier.warn(
                                project,
                                "No screens crawled",
                                "The crawl reached 0 screens, so no tests were generated. Common causes: the " +
                                    "device/emulator isn't connected, Appium isn't running at the configured " +
                                    "server, or the app package / UDID is wrong. See the Logs tab for details.",
                            )
                        } else if (endedEarly != null) {
                            // Lead with what WAS written (real tests) + where, and keep the
                            // "Open folder" action — the crawl stopping early doesn't make the
                            // partial kit worthless, and it must not read as "nothing produced".
                            // The device error goes last, as the reason it's partial.
                            notifyKit(
                                project,
                                "Partial kit — the crawl ended early",
                                "Wrote $cases test case(s) from $screens screen(s) reached$extra$crashNote$defectNote$gapNote" +
                                    "\nWritten to: $output$cleanupNote$tierNote" +
                                    "\n\nWhy it stopped: $endedEarly",
                                (output as? String),
                                NotificationType.WARNING,
                            )
                        } else {
                            notifyKit(
                                project,
                                "Test kit generated",
                                "$screens screen(s), $cases test case(s)$extra$crashNote$defectNote$gapNote" +
                                    "\nWritten to: $output$cleanupNote$tierNote",
                                (output as? String),
                                NotificationType.INFORMATION,
                            )
                        }
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        Notifier.error(project, "Generation failed", ex.message ?: "Unknown error")
                    }
                }
            }
        })
    }

    /** Return a device id to crawl on. Auto-degradation: use the given one, else a running
     *  device of this platform, else boot a candidate (an AVD / a shut-down simulator) and
     *  wait for it. Throws a friendly message only when there's nothing to boot. */
    private fun ensureDevice(
        daemonService: MTRDaemonService,
        platform: String,
        deviceId: String,
        indicator: ProgressIndicator,
    ): String {
        if (deviceId.isNotEmpty()) return deviceId
        runningDeviceFor(daemonService, platform)?.let { return it }

        val target = firstBootCandidate(daemonService, platform)
            ?: throw IllegalStateException(
                "No $platform device or emulator available. Connect a device or create an emulator, then try again.",
            )
        indicator.text = "No device running — booting $target…"
        // The daemon watches the emulator/simulator for a moment and answers started:false
        // with its own diagnosis (unknown or locked AVD, missing KVM, no emulator binary).
        // Report that immediately — discarding it left the user watching a 2-minute poll
        // end in "Timed out waiting to boot", which names the wrong cause.
        val started = daemonService.startDevice(platform, target)
        if (started?.get("started")?.asBoolean != true) {
            val detail = started?.get("error")?.let { if (it.isJsonNull) null else it.asString }
            throw IllegalStateException("Couldn't boot $target" + (detail?.let { ": $it" } ?: "."))
        }
        val deadline = System.currentTimeMillis() + 120_000
        while (System.currentTimeMillis() < deadline) {
            // Cancelled mid-boot: stop waiting; the caller sees isCanceled and stops too.
            if (indicator.isCanceled) return ""
            runningDeviceFor(daemonService, platform)?.let { return it }
            Thread.sleep(3_000)
        }
        throw IllegalStateException("Timed out waiting for $target to boot.")
    }

    /** A running/connected device of the platform, or null. */
    private fun runningDeviceFor(daemonService: MTRDaemonService, platform: String): String? {
        val devices = daemonService.listDevices(platform)?.getAsJsonArray("devices") ?: return null
        return devices.firstNotNullOfOrNull {
            val d = it.asJsonObject
            val running = (d.get("status")?.asString ?: "") in setOf("online", "booted")
            if (running && (d.get("platform")?.asString ?: "") == platform) d.get("id")?.asString else null
        }
    }

    /** A bootable target: the user's preferred emulator/simulator from settings when it's among
     *  the candidates, else the first AVD (Android) / shut-down simulator (iOS). Null if none. */
    private fun firstBootCandidate(daemonService: MTRDaemonService, platform: String): String? {
        val settings = MTRSettings.getInstance()
        if (platform == "android") {
            val avds = daemonService.listAvds()?.getAsJsonArray("avds")?.mapNotNull { it.asString } ?: return null
            val preferred = settings.defaultEmulatorName.trim()
            return avds.firstOrNull { it == preferred } ?: avds.firstOrNull()
        }
        val sims = (daemonService.listDevices("ios")?.getAsJsonArray("devices") ?: return null)
            .map { it.asJsonObject }
            .filter { (it.get("status")?.asString ?: "") == "shutdown" }
        val preferred = settings.defaultSimulatorName.trim()
        return (sims.firstOrNull { (it.get("name")?.asString ?: "") == preferred } ?: sims.firstOrNull())
            ?.get("id")?.asString
    }

    /** ONE kit for a project's Android and iOS apps via the engine's kit/generateCrossPlatform:
     *  both crawled at once (each on its own device), merged into one suite whose tests pick
     *  their platform at run time. Reports what each platform contributed. */
    private fun generateCrossPlatform(project: Project, daemonService: MTRDaemonService, configs: List<Map<String, Any>>) {
        // Cancellable, like the single-kit path (see runCrawlJob): both crawls stop at their next step.
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Generating one suite for Android + iOS", true) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                indicator.text = "Crawling the Android and the iOS app…"
                try {
                    val result = runCrawlJob(daemonService, indicator, "kit/generateCrossPlatform", mapOf("configs" to configs))
                    val platforms = result.getAsJsonObject("platforms")
                    val perPlatform = listOf("android" to "Android", "ios" to "iOS").joinToString("\n") { (key, name) ->
                        val r = platforms?.getAsJsonObject(key)
                        "• $name — ${r?.get("screens")?.asInt ?: 0} screen(s)${partialNote(r)}"
                    }
                    val partial = listOf("android", "ios").any { partialNote(platforms?.getAsJsonObject(it)).isNotEmpty() }
                    val cases = result.get("cases")?.asInt ?: 0
                    val output = result.get("output")?.asString ?: ""
                    val gaps = buildString {
                        val defects = result.get("defects")?.asInt ?: 0
                        if (defects > 0) append("\n🐞 $defects defect test(s) → platforms/*/defects.md")
                        val notGenerated = result.get("not_generated")?.asInt ?: 0
                        val failed = result.getAsJsonObject("errors")?.keySet()?.size ?: 0
                        if (notGenerated > 0 || failed > 0) append("\n⚠️ see generation-report.md")
                    }
                    ApplicationManager.getApplication().invokeLater {
                        val body = "$perPlatform\nRun it on either with MOBISCOUT_PLATFORM=android|ios.\n$output$gaps"
                        if (partial) {
                            Notifier.warn(project, "Partial suite for Android + iOS: $cases scenario(s)", body)
                        } else {
                            Notifier.info(project, "One suite for Android + iOS: $cases scenario(s)", body)
                        }
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        Notifier.error(project, "Generation failed", ex.message ?: "Unknown error")
                    }
                }
            }
        })
    }

    /** Generate a kit for several apps at once (a project's Android + iOS apps) via the
     *  engine's kit/generateMany — crawled in parallel, each on its own device — and report
     *  a per-app summary in one notification. */
    private fun generateMany(project: Project, daemonService: MTRDaemonService, configs: List<Map<String, Any>>) {
        // Cancellable, like the single-kit path (see runCrawlJob): running crawls stop at their next
        // step, and apps not started yet are skipped.
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Generating ${configs.size} kits", true) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                indicator.text = "Crawling ${configs.size} apps in parallel…"
                try {
                    val result = runCrawlJob(
                        daemonService,
                        indicator,
                        "kit/generateMany",
                        mapOf("configs" to configs, "parallel" to true),
                    )
                    val results = result.getAsJsonArray("results")
                    val failed = results.count { r ->
                        r.asJsonObject.get("error")?.takeIf { !it.isJsonNull } != null
                    }
                    val partial = results.any { partialNote(it.asJsonObject).isNotEmpty() }
                    val lines = results.joinToString("\n") { el ->
                        val r = el.asJsonObject
                        val pkg = r.get("package")?.asString ?: "?"
                        val err = r.get("error")?.takeIf { !it.isJsonNull }?.asString
                        if (err != null) "• $pkg — failed: $err"
                        else "• $pkg — ${r.get("screens")?.asInt ?: 0} screen(s), ${r.get("cases")?.asInt ?: 0} case(s)${partialNote(r)}"
                    }
                    ApplicationManager.getApplication().invokeLater {
                        val title = "Generated ${configs.size - failed}/${configs.size} kits"
                        // All failed, or any kit partial → warn; otherwise a normal info summary.
                        if (failed == configs.size || partial) Notifier.warn(project, title, lines)
                        else Notifier.info(project, title, lines)
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        Notifier.error(project, "Generation failed", ex.message ?: "Unknown error")
                    }
                }
            }
        })
    }

    /**
     * A one-line tier note for the result notification: empty on the unlimited
     * open-core engine; on a Mobiscout-PRO free tier it names the quota, and adds
     * an upgrade nudge when this kit actually hit the screen/test cap. Best-effort
     * — any lookup failure just omits the note.
     */
    private fun tierNote(daemonService: MTRDaemonService, screens: Int, cases: Int): String {
        return try {
            val lic = daemonService.licenseStatus()
            if (lic?.get("unlimited")?.asBoolean != false) return ""
            fun intOrNull(key: String): Int? = lic.get(key)?.let { if (it.isJsonNull) null else it.asInt }
            val maxScreens = intOrNull("max_screens")
            val maxTests = intOrNull("max_tests")
            val limits = listOfNotNull(maxScreens?.let { "$it screens" }, maxTests?.let { "$it tests" }).joinToString(" / ")
            val clipped = (maxScreens != null && screens >= maxScreens) || (maxTests != null && cases >= maxTests)
            if (clipped) {
                "\nFree tier — capped at $limits. Upgrade to Mobiscout PRO for unlimited."
            } else {
                "\nFree tier ($limits)."
            }
        } catch (ex: Exception) {
            ""
        }
    }

    /** Kit-written notification with an "Open folder" action — the kit is on disk; the first
     *  thing a user wants is to see it, not copy a path out of notification text. Used for BOTH
     *  a full kit and a partial (crawl-ended-early) one, so the tests and their location always
     *  lead and always carry the open action — even a partial run wrote real tests, and burying
     *  that under a device error (with no way to open the folder) reads as "nothing happened". */
    private fun notifyKit(
        project: Project,
        title: String,
        content: String,
        outputDir: String?,
        type: NotificationType,
    ) {
        val notification = NotificationGroupManager.getInstance()
            .getNotificationGroup("Mobiscout Framework")
            .createNotification(title, content, type)
        val dir = outputDir?.let { File(it) }
        if (dir != null && dir.isDirectory) {
            notification.addAction(NotificationAction.createSimpleExpiring("Open folder") {
                RevealFileAction.openDirectory(dir)
            })
        }
        notification.notify(project)
    }

    private companion object {
        // The engine caps the crawl itself (wall-clock budget, default 600 s); the full
        // kit/generate then adds driver/Appium setup, codegen, scaffold and file writes on top.
        // Give the RPC generous slack over that budget so a legitimate long crawl that runs to
        // its own self-termination isn't reported as "no response from daemon" while the engine
        // finishes and writes the kit. (The JsonRpcClient default equals the crawl budget.)
        private const val KIT_RPC_TIMEOUT_MS = 1_800_000L // 30 min

        // kit/cancel only sets a flag in the engine, answered at once by its reader thread.
        private const val CANCEL_RPC_TIMEOUT_MS = 10_000L
    }

    /**
     * Run a crawl job ([method] = kit/generate, kit/generateMany, kit/generateCrossPlatform) and
     * return its result, cancellable from the progress bar. Cancel asks the engine to stop at the
     * crawl's next step (kit/cancel); the job then still answers — with the kit built from the
     * screens explored so far, flagged `ended_early` — so a cancel never throws a long crawl away.
     */
    private fun runCrawlJob(
        daemonService: MTRDaemonService,
        indicator: ProgressIndicator,
        method: String,
        params: Map<String, Any>,
    ): JsonObject {
        val client = daemonService.getClient() ?: throw IllegalStateException("No response from daemon")
        return client.callCancellable(
            method,
            params,
            KIT_RPC_TIMEOUT_MS,
            isCancelled = { indicator.isCanceled },
            onCancel = {
                indicator.text = "Stopping the crawl — keeping what it explored so far…"
                try {
                    client.call("kit/cancel", timeoutMs = CANCEL_RPC_TIMEOUT_MS)
                } catch (ex: Exception) {
                    // The crawl still ends on its own wall-clock budget; nothing else to do.
                }
            },
        ).getResultOrThrow()
    }

    /** " (partial — <why>)" for a summary whose crawl stopped early (device error or a cancel),
     *  else "". Its counts are how far the crawl got, not the app's shape — never report it as whole. */
    private fun partialNote(summary: JsonObject?): String {
        val why = summary?.get("ended_early")?.takeIf { !it.isJsonNull }?.asString ?: return ""
        return " (partial — $why)"
    }
}
