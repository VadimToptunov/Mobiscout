package com.mobiletest.recorder.actions

import com.google.gson.Gson
import com.intellij.ide.BrowserUtil
import com.intellij.ide.actions.RevealFileAction
import com.intellij.ide.projectView.ProjectView
import com.intellij.notification.NotificationAction
import com.intellij.notification.NotificationType
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.ex.ActionUtil
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.progress.ProgressIndicator
import com.intellij.openapi.progress.ProgressManager
import com.intellij.openapi.progress.Task
import com.intellij.openapi.fileEditor.FileDocumentManager
import com.intellij.openapi.fileEditor.OpenFileDescriptor
import com.intellij.openapi.project.Project
import com.intellij.openapi.vfs.LocalFileSystem
import com.intellij.openapi.vfs.VfsUtil
import com.intellij.util.io.HttpRequests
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
        withEngine(project, daemonService) { openDialogAndRun(project, daemonService) }
    }

    /** Run [then] on the EDT once the engine is up. First use starts it (which may download an
     *  ~85 MB binary) OFF the EDT with a progress indicator, instead of freezing the IDE; a
     *  failed start says why (a missing release, no CLI, a failed health check) and offers
     *  Retry — never a blanket "check your internet connection". */
    private fun withEngine(project: Project, daemonService: MTRDaemonService, then: () -> Unit) {
        if (daemonService.getClient() != null) {
            then() // engine already up
            return
        }
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Starting the Mobiscout engine", false) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                indicator.text = "Preparing the engine (first run may download it)…"
                daemonService.start()
            }

            override fun onFinished() {
                ApplicationManager.getApplication().invokeLater {
                    if (daemonService.getClient() != null) {
                        then()
                    } else {
                        Notifier.error(
                            project,
                            "Couldn't start the engine",
                            daemonService.lastStartError ?: "The engine didn't start.",
                            Notifier.retryAction { withEngine(project, daemonService, then) },
                            Notifier.showEngineLogAction(project),
                        )
                    }
                }
            }
        })
    }

    /** One single-app run as the dialog configured it — kept whole so Retry and Crawl deeper
     *  can run it again without reopening the dialog. */
    private data class SingleRun(
        val params: Map<String, Any>,
        val buildPath: String,
        val uninstallAfter: Boolean,
        val deviceId: String,
        val appPackage: String,
        val platform: String,
    )

    private fun openDialogAndRun(project: Project, daemonService: MTRDaemonService) {
        val dialog = GenerateKitDialog(project)
        if (!dialog.showAndGet()) return

        // One-click orchestration hints (install → crawl → cleanup), collected once
        // on the EDT before the background task — install a build first, then
        // optionally uninstall the app when the crawl finishes.
        val run = SingleRun(
            params = dialog.params(),
            buildPath = dialog.buildPathToInstall(),
            uninstallAfter = dialog.uninstallAfter(),
            deviceId = dialog.deviceId(),
            appPackage = dialog.appPackage(),
            platform = dialog.platform(),
        )

        if (run.buildPath.isNotEmpty() && run.deviceId.isEmpty()) {
            Notifier.error(
                project,
                "Install build",
                "Pick a device to install the build on — install needs a target device.",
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

        runSingle(project, daemonService, run)
    }

    private fun runSingle(project: Project, daemonService: MTRDaemonService, run: SingleRun) {
        val params = HashMap(run.params) // mutable: auto-degradation may inject the booted device
        val buildPath = run.buildPath
        val uninstallAfter = run.uninstallAfter
        val appPackage = run.appPackage
        val platform = run.platform
        val retry = Notifier.retryAction { withEngine(project, daemonService) { runSingle(project, daemonService, run) } }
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
                    val device = ensureDevice(daemonService, platform, run.deviceId, indicator)
                    // Cancelled while booting: nothing is on the device yet, so just stop.
                    if (indicator.isCanceled) return
                    params["udid"] = device

                    // 1. Install the build on the device, if one was given — the chosen one, or the
                    //    one step 0 found or booted. Fail the whole run on an install failure —
                    //    there is nothing to crawl.
                    if (buildPath.isNotEmpty()) {
                        indicator.text = "Installing $buildPath on $device…"
                        val install = daemonService.installApp(platform, device, buildPath)
                        val ok = install?.get("ok")?.asBoolean ?: false
                        if (!ok) {
                            val detail = install?.get("detail")?.asString ?: "No response from the engine."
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
                    val result = runCrawlJob(daemonService, indicator, "kit/generate", params, KitReport.crawlRpcTimeoutMs(listOf(params), sequential = false))

                    val screens = result.get("screens")?.asInt ?: 0
                    val cases = result.get("cases")?.asInt ?: 0 // the crawl's cases: what the test quota counts
                    val tests = KitReport.testsText(result) // what the kit holds, as its README says
                    val output = result.get("output")?.asString ?: params["output"]
                    val scaffolded = result.get("scaffolded")?.let { if (it.isJsonNull) null else it.asString }
                    val extra = if (scaffolded != null) " · runnable $scaffolded project" else ""
                    // A crash the app dropped mid-crawl is captured into crashes/ —
                    // surface it, it's usually the most valuable thing a crawl finds.
                    val crashes = result.get("crashes")?.asInt ?: 0
                    val crashNote = if (crashes > 0) " · ⚠️ $crashes crash(es) → crashes/" else ""
                    // Defects the crawl tied to a tap get their own notification (notifyDefects).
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
                    val endedEarly = KitReport.endedEarly(result)
                    val stopLine = KitReport.stopReasonText(result, KitReport.maxSteps(params))?.let { "\n$it" } ?: ""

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
                    val (tierNote, upsell) = tierNote(daemonService, screens, cases)
                    val outputDir = output as? String
                    refreshKit(outputDir)

                    ApplicationManager.getApplication().invokeLater {
                        if (screens == 0) {
                            // 0 screens means the crawl never reached the app — a failure,
                            // not a success. Lead with the real cause when the engine named one
                            // (a device error, a cancel); else the usual causes. The engine log
                            // is where the detail is — the Logs tab only shows the device's.
                            Notifier.warn(
                                project,
                                "No screens crawled",
                                endedEarly?.let { "The crawl stopped before reaching a screen: $it" }
                                    ?: ("The crawl reached 0 screens, so no tests were generated. Common causes: the " +
                                        "device/emulator isn't connected, Appium isn't running at the configured " +
                                        "server, or the app package / UDID is wrong."),
                                retry,
                                Notifier.showEngineLogAction(project),
                            )
                            return@invokeLater
                        }
                        val deeper = if (KitReport.canCrawlDeeper(result)) {
                            val deeperRun = run.copy(params = KitReport.deeperParams(run.params, KitReport.string(result, "stop_reason")))
                            crawlDeeperAction(KitReport.maxSteps(deeperRun.params)) {
                                withEngine(project, daemonService) { runSingle(project, daemonService, deeperRun) }
                            }
                        } else {
                            null
                        }
                        if (endedEarly != null) {
                            // Lead with what WAS written (real tests) + where, and keep the
                            // "Open folder" action — the crawl stopping early doesn't make the
                            // partial kit worthless, and it must not read as "nothing produced".
                            // The device error goes last, as the reason it's partial.
                            notifyKit(
                                project,
                                "Partial kit — the crawl ended early",
                                "Wrote $tests from $screens screen(s) reached$extra$crashNote$gapNote" +
                                    "\nWritten to: $output$cleanupNote$tierNote" +
                                    "\n\nWhy it stopped: $endedEarly",
                                NotificationType.WARNING,
                                outputDir,
                                result,
                                outputDir,
                                deeper,
                            )
                        } else {
                            notifyKit(
                                project,
                                "Test kit generated",
                                "$screens screen(s), $tests$extra$crashNote$gapNote$stopLine" +
                                    "\nWritten to: $output$cleanupNote$tierNote",
                                NotificationType.INFORMATION,
                                outputDir,
                                result,
                                outputDir,
                                deeper,
                            )
                        }
                        notifyDefects(project, result, outputDir)
                        maybeAskForReview(project, KitReport.testCount(result), partial = endedEarly != null, upsell = upsell)
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        notifyFailure(project, ex, retry)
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
            ?: throw NoDeviceException(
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
            throw NoDeviceException("Couldn't boot $target" + (detail?.let { ": $it" } ?: "."))
        }
        val deadline = System.currentTimeMillis() + 120_000
        while (System.currentTimeMillis() < deadline) {
            // Cancelled mid-boot: stop waiting; the caller sees isCanceled and stops too.
            if (indicator.isCanceled) return ""
            runningDeviceFor(daemonService, platform)?.let { return it }
            Thread.sleep(3_000)
        }
        throw NoDeviceException("Timed out waiting for $target to boot.")
    }

    /** No device to crawl on — the fix is a device or the preferred emulator in Settings, so
     *  the failure offers Settings rather than the engine log. */
    private class NoDeviceException(message: String) : IllegalStateException(message)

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
                val retry = Notifier.retryAction {
                    withEngine(project, daemonService) { generateCrossPlatform(project, daemonService, configs) }
                }
                try {
                    val result = runCrawlJob(
                        daemonService,
                        indicator,
                        "kit/generateCrossPlatform",
                        mapOf("configs" to configs),
                        // The two platforms crawl at once, each on its own device.
                        KitReport.crawlRpcTimeoutMs(configs, sequential = false),
                    )
                    val platforms = result.getAsJsonObject("platforms")
                    val names = listOf("android" to "Android", "ios" to "iOS")
                    val maxSteps = configs.firstOrNull()?.let { KitReport.maxSteps(it) }
                    val perPlatform = names.joinToString("\n") { (key, name) ->
                        KitReport.platformLine(name, platforms?.getAsJsonObject(key), maxSteps)
                    }
                    val partial = names.any { (key, _) -> KitReport.endedEarly(platforms?.getAsJsonObject(key)) != null }
                    val screens = KitReport.int(result, "screens")
                    val cases = KitReport.int(result, "cases")
                    val output = KitReport.string(result, "output")
                    val gaps = buildString {
                        val notGenerated = result.get("not_generated")?.asInt ?: 0
                        val failed = result.getAsJsonObject("errors")?.keySet()?.size ?: 0
                        if (notGenerated > 0 || failed > 0) append("\n⚠️ see generation-report.md")
                    }
                    // Deeper re-run: each platform's budget doubled by what stopped THAT platform.
                    val deeperConfigs = if (names.any { (key, _) -> KitReport.canCrawlDeeper(platforms?.getAsJsonObject(key)) }) {
                        configs.map { cfg ->
                            val stop = KitReport.string(platforms?.getAsJsonObject(cfg["platform"] as? String ?: ""), "stop_reason")
                            KitReport.deeperParams(cfg, stop)
                        }
                    } else {
                        null
                    }
                    refreshKit(output)
                    ApplicationManager.getApplication().invokeLater {
                        if (screens == 0) {
                            Notifier.warn(project, "No screens crawled", perPlatform, retry, Notifier.showEngineLogAction(project))
                            return@invokeLater
                        }
                        val body = "$perPlatform\nRun it on either with MOBISCOUT_PLATFORM=android|ios.\nWritten to: $output$gaps"
                        val deeper = deeperConfigs?.let { deeperCfgs ->
                            crawlDeeperAction(KitReport.maxSteps(deeperCfgs.first())) {
                                withEngine(project, daemonService) { generateCrossPlatform(project, daemonService, deeperCfgs) }
                            }
                        }
                        notifyKit(
                            project,
                            if (partial) "Partial suite for Android + iOS: $cases scenario(s)" else "One suite for Android + iOS: $cases scenario(s)",
                            body,
                            if (partial) NotificationType.WARNING else NotificationType.INFORMATION,
                            output,
                            result,
                            output,
                            deeper,
                        )
                        notifyDefects(project, result, output)
                        maybeAskForReview(project, cases, partial = partial, upsell = false)
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        notifyFailure(project, ex, retry)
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
                val retry = Notifier.retryAction {
                    withEngine(project, daemonService) { generateMany(project, daemonService, configs) }
                }
                try {
                    val result = runCrawlJob(
                        daemonService,
                        indicator,
                        "kit/generateMany",
                        mapOf("configs" to configs, "parallel" to true),
                        // Configs that share a device crawl one after another.
                        KitReport.crawlRpcTimeoutMs(configs, sequential = true),
                    )
                    val results = result.getAsJsonArray("results").map { it.asJsonObject }
                    val failed = results.count { KitReport.string(it, "error") != null }
                    val partial = results.any { KitReport.endedEarly(it) != null }
                    val maxSteps = configs.firstOrNull()?.let { KitReport.maxSteps(it) }
                    val lines = results.joinToString("\n") { r ->
                        KitReport.platformLine(KitReport.string(r, "package") ?: "?", r, maxSteps)
                    }
                    // The kits share one parent (each app writes <output>/<package>); the first good
                    // kit's README and entry test are the ones opened.
                    val folder = (configs.firstOrNull()?.get("output") as? String)?.let { File(it).parent }
                    val first = results.firstOrNull { KitReport.string(it, "error") == null && KitReport.int(it, "screens") > 0 }
                    val deeperConfigs = if (results.any { KitReport.canCrawlDeeper(it) }) {
                        configs.map { cfg ->
                            val r = results.firstOrNull { KitReport.string(it, "package") == cfg["package"] }
                            KitReport.deeperParams(cfg, KitReport.string(r, "stop_reason"))
                        }
                    } else {
                        null
                    }
                    refreshKit(folder)
                    ApplicationManager.getApplication().invokeLater {
                        val title = "Generated ${configs.size - failed}/${configs.size} kits"
                        if (first == null) {
                            // Nothing usable was written: no kit to open, only the causes.
                            Notifier.warn(project, title, lines, retry, Notifier.showEngineLogAction(project))
                            return@invokeLater
                        }
                        val deeper = deeperConfigs?.let { deeperCfgs ->
                            crawlDeeperAction(KitReport.maxSteps(deeperCfgs.first())) {
                                withEngine(project, daemonService) { generateMany(project, daemonService, deeperCfgs) }
                            }
                        }
                        // Any app failed or partial → warn; otherwise a normal info summary.
                        notifyKit(
                            project,
                            title,
                            "$lines\nWritten to: $folder",
                            if (failed > 0 || partial) NotificationType.WARNING else NotificationType.INFORMATION,
                            folder,
                            first,
                            KitReport.string(first, "output"),
                            deeper,
                        )
                        results.forEach { notifyDefects(project, it, KitReport.string(it, "output")) }
                        val tests = results.sumOf { KitReport.testCount(it) }
                        maybeAskForReview(project, tests, partial = partial || failed > 0, upsell = false)
                    }
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        notifyFailure(project, ex, retry)
                    }
                }
            }
        })
    }

    /**
     * A one-line tier note for the result notification: empty on the unlimited
     * open-core engine; on a Mobiscout-PRO free tier it names the quota, and adds
     * an upgrade nudge when this kit actually hit the screen/test cap. Best-effort
     * — any lookup failure just omits the note. The flag is true when the nudge (an
     * upsell) is in it, so no review prompt is shown beside it.
     */
    private fun tierNote(daemonService: MTRDaemonService, screens: Int, cases: Int): Pair<String, Boolean> {
        return try {
            val lic = daemonService.licenseStatus()
            if (lic?.get("unlimited")?.asBoolean != false) return "" to false
            fun intOrNull(key: String): Int? = lic.get(key)?.let { if (it.isJsonNull) null else it.asInt }
            val maxScreens = intOrNull("max_screens")
            val maxTests = intOrNull("max_tests")
            val limits = listOfNotNull(maxScreens?.let { "$it screens" }, maxTests?.let { "$it tests" }).joinToString(" / ")
            val clipped = (maxScreens != null && screens >= maxScreens) || (maxTests != null && cases >= maxTests)
            if (clipped) {
                "\nFree tier — capped at $limits. Upgrade to Mobiscout PRO for unlimited." to true
            } else {
                "\nFree tier ($limits)." to false
            }
        } catch (ex: Exception) {
            "" to false
        }
    }

    /**
     * The kit-written notification, the same shape for a single, a cross-platform and a
     * generate-all run. It puts the result in front of the user instead of in a path: the kit
     * folder is selected in the Project view and the README and the entry-screen test open in
     * the editor ([readmeSummary]'s `readme` / `primary_test`, when the engine reports them).
     * Used for BOTH a full kit and a partial one — even a partial run wrote real tests, and
     * burying that under a device error reads as "nothing happened".
     */
    private fun notifyKit(
        project: Project,
        title: String,
        content: String,
        type: NotificationType,
        folder: String?,
        readmeSummary: JsonObject?,
        kitDir: String?,
        crawlDeeper: AnAction?,
    ) {
        val readme = KitReport.resolve(KitReport.string(readmeSummary, "readme"), kitDir)?.takeIf { it.isFile }
        val primaryTest = KitReport.resolve(KitReport.string(readmeSummary, "primary_test"), kitDir)?.takeIf { it.isFile }
        val dir = folder?.let { File(it) }?.takeIf { it.isDirectory }
        val actions = listOfNotNull(
            readme?.let { f -> NotificationAction.createSimple("Open README") { Notifier.openInEditor(project, f) } },
            dir?.let { d -> NotificationAction.createSimple("Open folder") { RevealFileAction.openDirectory(d) } },
            crawlDeeper,
        )
        when (type) {
            NotificationType.WARNING -> Notifier.warn(project, title, content, *actions.toTypedArray())
            else -> Notifier.info(project, title, content, *actions.toTypedArray())
        }
        // Show the payoff: the entry test behind, the README in front (it says how to run it).
        primaryTest?.let { Notifier.openInEditor(project, it, focus = false) }
        readme?.let { Notifier.openInEditor(project, it, focus = true) }
        dir?.let { LocalFileSystem.getInstance().findFileByIoFile(it) }?.let {
            ProjectView.getInstance(project).select(null, it, false)
        }
    }

    /** Pull the freshly written kit into the VFS, on the calling background thread — the engine
     *  wrote it behind the IDE's back, so without this the Project view and editor don't see it. */
    private fun refreshKit(dir: String?) {
        if (dir == null) return
        LocalFileSystem.getInstance().refreshAndFindFileByIoFile(File(dir))?.let {
            VfsUtil.markDirtyAndRefresh(false, true, true, it)
        }
    }

    private fun crawlDeeperAction(steps: Int, rerun: () -> Unit): AnAction =
        NotificationAction.createSimpleExpiring("Crawl deeper ($steps steps)", rerun)

    /**
     * A defect is the strongest thing a crawl finds, so it gets its own notification rather than
     * a suffix on the kit one: what broke and where, with the failing test and the crash log a
     * click away. An engine that reports only a count still gets the notification, pointing at
     * defects.md.
     */
    private fun notifyDefects(project: Project, summary: JsonObject, kitDir: String?) {
        val count = KitReport.defectCount(summary)
        if (count == 0) return
        val defects = KitReport.defects(summary)
        val title = if (count == 1) "Found 1 bug" else "Found $count bugs"
        val body = buildString {
            defects.take(3).forEach { append("• ${it.headline()}\n") }
            if (defects.size > 3) append("…and ${defects.size - 3} more\n")
            append("Each is a test marked `defect` that fails until the bug is fixed.")
        }
        val withTest = defects.firstOrNull { KitReport.resolve(it.testFile, kitDir)?.isFile == true }
        val crashLog = defects.firstNotNullOfOrNull { d -> KitReport.resolve(d.crashFile, kitDir)?.takeIf { it.isFile } }
            ?: kitDir?.let { File(it, "crashes").listFiles()?.filter { f -> f.isFile }?.minByOrNull { f -> f.name } }
        val actions = listOfNotNull(
            withTest?.let { d ->
                NotificationAction.createSimple("Open test") { openTest(project, KitReport.resolve(d.testFile, kitDir)!!, d.testName) }
            },
            crashLog?.let { f -> NotificationAction.createSimple("Open crash log") { Notifier.openInEditor(project, f) } },
        ) + KitReport.defectLists(summary, kitDir).map { (label, f) ->
            NotificationAction.createSimple(label) { Notifier.openInEditor(project, f) }
        }
        Notifier.warn(project, title, body, *actions.toTypedArray())
    }

    /** Open [file] at the test named [testName] (its first mention), else at the top. */
    private fun openTest(project: Project, file: File, testName: String?) {
        val vf = LocalFileSystem.getInstance().refreshAndFindFileByIoFile(file) ?: return
        val offset = testName?.let { FileDocumentManager.getInstance().getDocument(vf)?.text?.indexOf(it) }
            ?.takeIf { it >= 0 } ?: 0
        OpenFileDescriptor(project, vf, offset).navigate(true)
    }

    /** A failed run in plain words, with the fix a click away: Settings when there's no device
     *  to crawl on, else the engine log (where the detail is). Both offer Retry. */
    private fun notifyFailure(project: Project, ex: Exception, retry: AnAction) {
        val fix = if (ex is NoDeviceException) Notifier.openSettingsAction(project) else Notifier.showEngineLogAction(project)
        Notifier.error(project, "Generation failed", Notifier.userMessage(ex), retry, fix)
    }

    /**
     * Ask once for a Marketplace review — after the second complete kit, never beside an
     * upsell or after a partial run (see [KitReport.shouldAskForReview]).
     */
    private fun maybeAskForReview(project: Project, cases: Int, partial: Boolean, upsell: Boolean) {
        val settings = MTRSettings.getInstance()
        if (partial) return
        settings.kitSuccessCount += 1
        if (!KitReport.shouldAskForReview(settings.kitSuccessCount, settings.reviewAsked, upsell, partial)) return
        settings.reviewAsked = true
        Notifier.info(
            project,
            "Enjoying Mobiscout?",
            "Mobiscout wrote $cases test(s) for you. A Marketplace review helps a lot.",
            NotificationAction.createSimpleExpiring("Rate Mobiscout") { openMarketplaceReviews() },
            NotificationAction.createSimpleExpiring("Don't ask again") {},
        )
    }

    /** The plugin's Marketplace reviews page. Its numeric Marketplace id isn't in the repo (the
     *  listing may not exist yet), and the reviews URL needs it, so it's looked up from the
     *  plugin.xml id through the Marketplace API; anything short of a hit opens the Marketplace
     *  search for Mobiscout instead of a dead link. */
    private fun openMarketplaceReviews() {
        ApplicationManager.getApplication().executeOnPooledThread {
            val url = try {
                val record = HttpRequests.request(MARKETPLACE_PLUGIN_API)
                    .connectTimeout(MARKETPLACE_TIMEOUT_MS)
                    .readTimeout(MARKETPLACE_TIMEOUT_MS)
                    .readString()
                KitReport.reviewsUrl(Gson().fromJson(record, JsonObject::class.java))
            } catch (ex: Exception) {
                null
            }
            BrowserUtil.browse(url ?: MARKETPLACE_SEARCH)
        }
    }

    private companion object {
        // kit/cancel only sets a flag in the engine, answered at once by its reader thread.
        private const val CANCEL_RPC_TIMEOUT_MS = 10_000L

        // plugin.xml <id>. The Marketplace API resolves it to the listing (and its reviews page).
        private const val PLUGIN_XML_ID = "com.mobiletest.recorder"
        private const val MARKETPLACE_PLUGIN_API = "https://plugins.jetbrains.com/api/plugins/intellij/$PLUGIN_XML_ID"
        private const val MARKETPLACE_SEARCH = "https://plugins.jetbrains.com/search?search=Mobiscout"
        private const val MARKETPLACE_TIMEOUT_MS = 5_000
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
        // The engine caps the crawl itself (max_seconds); this waits for that budget plus slack
        // for setup and codegen (KitReport.crawlRpcTimeoutMs), so a legitimate long crawl that
        // runs to its own self-termination isn't reported as "no response" while the engine
        // finishes and writes the kit.
        timeoutMs: Long,
    ): JsonObject {
        val client = daemonService.getClient() ?: throw IllegalStateException("The Mobiscout engine isn't running.")
        return client.callCancellable(
            method,
            params,
            timeoutMs,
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
}
