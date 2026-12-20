package com.mobiletest.recorder.ui

import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.application.ModalityState
import com.intellij.openapi.fileChooser.FileChooser
import com.intellij.openapi.fileChooser.FileChooserDescriptorFactory
import com.intellij.openapi.project.Project
import com.intellij.openapi.ui.ComboBox
import com.intellij.openapi.ui.DialogWrapper
import com.intellij.openapi.ui.TextFieldWithBrowseButton
import com.intellij.openapi.ui.ValidationInfo
import com.intellij.openapi.ui.popup.JBPopupFactory
import com.intellij.openapi.util.Disposer
import com.intellij.openapi.util.text.StringUtil
import com.intellij.ui.DocumentAdapter
import com.intellij.ui.ScreenUtil
import com.intellij.ui.dsl.builder.COLUMNS_LARGE
import com.intellij.ui.dsl.builder.columns
import com.intellij.ui.dsl.builder.panel
import com.intellij.ui.SimpleListCellRenderer
import com.intellij.ui.components.JBCheckBox
import com.intellij.ui.components.JBLabel
import com.intellij.ui.components.JBPasswordField
import com.intellij.ui.components.JBScrollPane
import com.intellij.ui.components.JBTextField
import com.intellij.util.ui.JBUI
import com.intellij.util.ui.UIUtil
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.settings.MTRSettings
import java.awt.Dimension
import java.io.File
import javax.swing.JButton
import javax.swing.JComponent
import javax.swing.JList
import javax.swing.ScrollPaneConstants
import javax.swing.SwingWorker
import javax.swing.event.DocumentEvent

/**
 * Parameter form for "Generate Test Kit" — you configure *what you want*
 * (app, platform, language/framework, where results go, new vs existing
 * framework, device) and get the result. Every field maps to one `kit/generate`
 * parameter; nothing is a magic default. Pre-filled from the plugin settings.
 *
 * The menus are dependent: the Framework list holds only the frameworks that
 * exist for the chosen Language (so Java never offers pytest), and platform-only
 * options are hidden/disabled where they don't apply (Espresso is Android-only;
 * the Android backend is irrelevant for iOS).
 */
class GenerateKitDialog(private val project: Project) : DialogWrapper(project) {

    private val settings = MTRSettings.getInstance()
    private val daemonService = ApplicationManager.getApplication().getService(MTRDaemonService::class.java)

    // Language -> the frameworks it actually has, each as (menu label -> codegen
    // target id). BDD is just a Gherkin framework here, not a separate toggle.
    private val frameworksByLanguage: Map<String, List<Pair<String, String>>> = mapOf(
        "python" to listOf(
            "pytest" to "python_pytest",
            "pytest-bdd (Gherkin)" to "python_pytest_bdd",
            "Behave (Gherkin)" to "python_behave",
        ),
        "java" to listOf("TestNG" to "java_testng", "Cucumber (Gherkin)" to "java_cucumber"),
        "kotlin" to listOf(
            "Appium" to "kotlin_appium",
            "Cucumber (Gherkin)" to "kotlin_cucumber",
            "Espresso (Android)" to "kotlin_espresso",
        ),
        "javascript" to listOf("WebdriverIO" to "js_webdriverio", "Cucumber (Gherkin)" to "js_cucumber"),
        "csharp" to listOf("NUnit" to "csharp_nunit", "Reqnroll (Gherkin)" to "csharp_reqnroll"),
        // Maestro isn't a programming language — it's declarative YAML flows — but the
        // dialog groups targets under this control, so it lives here as its own entry.
        "maestro" to listOf("YAML flows" to "maestro"),
    )

    // The open project is detected when the dialog opens (package/platform filled in);
    // this button points detection at a different folder — a monorepo module, a sibling repo.
    private val detectButton = JButton("Detect in another folder…")
    // What the detection found (or didn't), so a filled form says where its values came from.
    private val detectStatus = hintLabel()
    private val packageField = JBTextField(30)
    private val platformCombo = comboBox("android", "ios")
    private val driverCombo = comboBox("adb", "appium")
    private val languageCombo = comboBox("python", "java", "javascript", "kotlin", "csharp", "maestro")
    private val frameworkCombo = ComboBox<String>()
    private val outputField = TextFieldWithBrowseButton()
    private val newProjectCheck = JBCheckBox("Create a new runnable project (scaffold)", settings.createNewFramework)
    // Device is a dropdown of the currently running/connected devices (shown by name),
    // populated from the engine — so you pick "iPhone 17" instead of hunting for a UDID.
    // Still editable, so a device the engine can't see yet can be typed in.
    private val udidCombo = ComboBox<String>().apply { isEditable = true }
    private val deviceNames = HashMap<String, String>() // udid -> friendly name
    private val devicePlatforms = LinkedHashMap<String, String>() // udid -> platform, in list order
    // "Looking for running devices…" while the list loads, and what an empty list means after.
    private val deviceHint = hintLabel()

    // The open project's detection has produced an answer (apps or none). Until then an engine
    // that comes up later retries it — the dialog can open while the engine is still starting.
    private var projectDetected = false

    // Refresh the device list (and retry detection) when the engine comes up while the dialog
    // is open: a list loaded before then is empty, and the user had to type the serial by hand.
    // The service fires on any thread; removed when the dialog is disposed.
    private val engineListener: (Boolean) -> Unit = { running ->
        if (running) {
            ApplicationManager.getApplication().invokeLater({
                if (!isDisposed) {
                    loadDevices()
                    if (!projectDetected) detectInProject()
                }
            }, ModalityState.any())
        }
    }

    // The apps the last detection found (the open project, or "Detect in another folder…").
    // When there's more than one, the checkbox offers to generate a kit for each in parallel
    // (each on its own device).
    private var detectedApps: List<JsonObject> = emptyList()
    private val generateAllCheck = JBCheckBox("Generate all detected apps in parallel", false)
        .apply { isVisible = false }

    // A project with an Android AND an iOS app: crawl both and write ONE suite whose tests run
    // on either platform (MOBISCOUT_PLATFORM picks it at run time). On by default when offered —
    // one suite to maintain instead of two diverging ones.
    private val crossPlatformCheck = JBCheckBox("One suite for Android + iOS (runs on both)", true)
        .apply { isVisible = false }
    private val serverField = JBTextField("http://localhost:4723", 24)
    private val maxStepsField = JBTextField("40", 5)
    private val maxDepthField = JBTextField("8", 5)
    private val launchArgsField = JBTextField(30)

    // Optional login the crawler applies on the first form it sees, so it can get
    // past the sign-in gate and map the app behind it. Sent as a `waypoints` fill
    // instruction the engine already understands. The plugin keeps none of it (no settings,
    // no PasswordSafe); the engine writes the values to the generated kit's `.env` — the one
    // file in the kit that holds them — so the kit's tests can sign in too.
    private val loginUserField = JBTextField(20)
    private val loginPassField = JBPasswordField().apply { columns = 20 }
    private val loginSubmitField = JBTextField("Log in", 12)

    // Second gate: a one-time code. Banking apps put 2FA behind the password, so a crawl
    // that can only pass the password still stops one screen short of the app. The engine
    // has always supported a `totp` waypoint; without these fields there was no way to
    // reach it from the IDE. The secret is the Base32 string from the authenticator
    // enrolment ("otpauth://...?secret=THIS"), used to compute the code locally.
    private val otpSecretField = JBPasswordField().apply { columns = 20 }
    private val otpSubmitField = JBTextField("Verify", 12)

    // Optional install → crawl → cleanup orchestration (not kit/generate params):
    // if a build is given it is installed on the device (UDID) before crawling.
    private val buildPathField = TextFieldWithBrowseButton()
    private val uninstallAfterCheck = JBCheckBox("Uninstall the app after crawling", false)
    private val fuzzCheck = JBCheckBox("Also generate fuzz tests (adversarial inputs per form)", false)

    init {
        title = "Generate Test Kit"
        platformCombo.selectedItem = if (settings.targetPlatform.name.equals("IOS", true)) "ios" else "android"
        languageCombo.selectedItem = dialogLanguage(settings.preferredLanguage, project.basePath)
        // Ids stay the model values (they map to kit/generate params); only the text shown changes.
        for (combo in listOf(platformCombo, driverCombo, languageCombo)) combo.renderer = labelRenderer { it }
        outputField.text = if (settings.createNewFramework) "mobile-tests" else settings.existingFrameworkPath
        // The field is narrow next to its label, so the tooltip carries the full resolved path —
        // a relative "mobile-tests" lands under the project root, which the field alone doesn't say.
        updateOutputTooltip()
        outputField.textField.document.addDocumentListener(object : DocumentAdapter() {
            override fun textChanged(e: DocumentEvent) = updateOutputTooltip()
        })

        // Keep the Framework list (and the Android-only backend) in sync with the
        // chosen Language/Platform — only ever showing what's actually available.
        reloadFrameworks()
        applyPlatform()
        languageCombo.addActionListener { reloadFrameworks() }
        platformCombo.addActionListener {
            reloadFrameworks()
            applyPlatform()
            // A listed device of the old platform would fail validation ("That device is android,
            // but the platform is set to ios") — swap it for one of the new platform, or none.
            val selected = selectedUdid()
            val device = reconcileDevice(selected, devicePlatforms.toList(), platformCombo.selectedItem as String)
            if (device != selected) udidCombo.selectedItem = device
        }

        // .apk is a file, .app is a bundle directory — allow either. Title/description
        // ride on the descriptor (the non-deprecated 2-arg overload, 2024.3+).
        buildPathField.addBrowseFolderListener(
            project,
            FileChooserDescriptorFactory.createSingleFileOrFolderDescriptor()
                .withTitle("Select a Build (.apk / .app)")
                .withDescription("The build is installed on the device (UDID) before crawling")
        )
        // Let the output dir be browsed too — a relative path is resolved against the project.
        outputField.addBrowseFolderListener(
            project,
            FileChooserDescriptorFactory.createSingleFolderDescriptor()
                .withTitle("Select the output directory")
                .withDescription("Where the generated test kit is written")
        )
        // A shown device name instead of a bare serial; set once, the items change on reload.
        // A customize()-override subclass, not SimpleListCellRenderer.create(...): that factory is
        // @Deprecated(forRemoval) from 2024.3 on (the verifier flags it against the 2026.x IDEs).
        udidCombo.renderer = object : SimpleListCellRenderer<String>() {
            override fun customize(list: JList<out String>, value: String?, index: Int, selected: Boolean, hasFocus: Boolean) {
                val udid = value ?: ""
                val name = deviceNames[udid]
                text = if (name.isNullOrBlank()) udid else "$name — $udid"
            }
        }
        daemonService.addStateListener(engineListener)
        Disposer.register(disposable) { daemonService.removeStateListener(engineListener) }
        loadDevices()
        detectInProject()
        detectButton.addActionListener { detectInAnotherFolder() }
        init()
    }

    private fun updateOutputTooltip() {
        outputField.textField.toolTipText = resolveOutput(outputField.text.trim().ifEmpty { "mobile-tests" })
    }

    /** Detect the app(s) in the open project as the dialog opens, so the form starts filled in
     *  rather than with a blank required package field. Quiet when the engine isn't up yet —
     *  [engineListener] retries once it is. */
    private fun detectInProject() {
        val base = project.basePath ?: return
        runDetect(base, auto = true)
    }

    /** Pick a different folder, detect its app(s) via the engine, and fill the form. */
    private fun detectInAnotherFolder() {
        // Use the IDE's own file chooser (consistent look, remembers the last dir) instead of
        // a bare Swing JFileChooser.
        val descriptor = FileChooserDescriptorFactory.createSingleFolderDescriptor()
            .withTitle("Select the Project Folder")
            .withDescription("Detect the app(s) in this project and fill the form")
        val dir = FileChooser.chooseFile(descriptor, project, null) ?: return
        runDetect(dir.path, auto = false)
    }

    /** Ask the engine for the app(s) under [path] and fill the form from them. [auto] is the
     *  on-open detection of the open project: it never overwrites a package the user already
     *  typed, never pops a chooser at them, and reports through [detectStatus] instead of the
     *  dialog's error line. */
    private fun runDetect(path: String, auto: Boolean) {
        detectButton.isEnabled = false
        if (!auto) setErrorText(null)
        if (auto) detectStatus.text = "Detecting the app in this project…"
        (object : SwingWorker<JsonArray?, Void>() {
            // Distinguish "engine couldn't answer" (null) from "no app in that folder" (empty
            // list) — otherwise a dead engine tells the user their valid project has no app.
            private var failed = false

            override fun doInBackground(): JsonArray? = try {
                val client = ApplicationManager.getApplication()
                    .getService(MTRDaemonService::class.java).getClient()
                if (client == null) {
                    failed = true
                    null
                } else {
                    client.call("project/detect", mapOf("path" to path)).getResultOrThrow().getAsJsonArray("apps")
                }
            } catch (e: Exception) {
                failed = true
                null
            }

            override fun done() {
                if (isDisposed) return
                detectButton.isEnabled = true
                if (failed) {
                    if (auto) {
                        // The engine may still be starting; engineListener retries when it's up.
                        detectStatus.text = ""
                        if (packageField.text.isBlank()) packageField.requestFocusInWindow()
                    } else {
                        setErrorText("Couldn't detect apps — is the engine running? Try again in a moment.")
                    }
                    return
                }
                if (auto) projectDetected = true
                val apps = get()
                detectedApps = apps?.map { it.asJsonObject } ?: emptyList()
                generateAllCheck.isVisible = detectedApps.size > 1
                generateAllCheck.text = "Generate all ${detectedApps.size} detected apps in parallel"
                val platforms = detectedApps.mapNotNull { it.get("platform")?.asString }.toSet()
                crossPlatformCheck.isVisible = platforms.containsAll(listOf("android", "ios"))
                if (auto) {
                    detectStatus.text = detectSummary(detectedApps)
                    detectStatus.toolTipText = detectTooltip(detectedApps)
                    growToFit()
                    // Don't overwrite a package typed while detection ran.
                    if (detectedApps.isNotEmpty() && packageField.text.isBlank()) {
                        fillFromApp(preferredApp(detectedApps, platformCombo.selectedItem as String), onOpen = true)
                    }
                    if (packageField.text.isBlank()) packageField.requestFocusInWindow()
                    return
                }
                detectStatus.text = ""
                detectStatus.toolTipText = null
                when {
                    apps == null || apps.size() == 0 -> setErrorText("No Android or iOS app found in that folder.")
                    apps.size() == 1 -> fillFromApp(apps[0].asJsonObject, onOpen = false)
                    else -> chooseApp(apps)
                }
            }
        }).execute()
    }

    /** Several apps in the project — let the user pick which one to configure. */
    private fun chooseApp(apps: JsonArray) {
        val labels = apps.map {
            val a = it.asJsonObject
            "${a.get("package").asString} (${a.get("platform").asString})"
        }
        JBPopupFactory.getInstance()
            .createPopupChooserBuilder(labels)
            .setTitle("Which app?")
            .setItemChosenCallback { chosen ->
                val idx = labels.indexOf(chosen)
                if (idx >= 0) fillFromApp(apps[idx].asJsonObject, onOpen = false)
            }
            .createPopup()
            .showInCenterOf(rootPane)
    }

    /** Fill package / platform (and, see [detectedBuild], the build) from a detected app, and
     *  auto-pick a connected device of that platform so an Android app lands on an Android
     *  device, not an iOS one. [onOpen] is the on-open detection of the open project. */
    private fun fillFromApp(app: JsonObject, onOpen: Boolean) {
        packageField.text = app.get("package")?.asString ?: ""
        val platform = app.get("platform")?.asString
        if (platform != null) {
            platformCombo.selectedItem = platform
            devicePlatforms.entries.firstOrNull { it.value == platform }?.let { udidCombo.selectedItem = it.key }
        }
        detectedBuild(app, onOpen)?.let { buildPathField.text = it }
    }

    /** (Re)populate the Device dropdown from the engine's running/connected devices, shown
     *  by friendly name. Best-effort: if the engine isn't running the combo stays empty
     *  and editable, so a UDID can still be typed. Runs on open and again whenever the engine
     *  comes up; keeps a device the user already picked or typed (see [chooseDevice]). */
    private fun loadDevices() {
        deviceHint.text = "Looking for running devices…"
        val app = ApplicationManager.getApplication()
        // The device enumeration (adb / simctl) can take seconds — do it off the EDT via the
        // shared DeviceList loader (no more hand-rolled device/list parsing here), then populate
        // the editable combo back on the EDT so opening the dialog never hangs.
        app.executeOnPooledThread {
            val found = try {
                DeviceList.load("all").filter { it.status != "shutdown" } // running only
            } catch (_: Exception) {
                emptyList() // engine down / no devices — leave the combo empty and editable
            }
            app.invokeLater({
                if (isDisposed) return@invokeLater
                val previous = selectedUdid()
                udidCombo.removeAllItems()
                deviceNames.clear()
                devicePlatforms.clear()
                for (device in found) {
                    deviceNames[device.id] = device.name
                    devicePlatforms[device.id] = device.platform
                    udidCombo.addItem(device.id)
                }
                udidCombo.selectedItem = chooseDevice(
                    previous,
                    found.map { it.id to it.platform },
                    platformCombo.selectedItem as String,
                )
                deviceHint.text = when {
                    found.isNotEmpty() -> ""
                    !daemonService.isRunning() -> "Waiting for the engine to start…"
                    else -> "None running — Generate boots one"
                }
                growToFit()
            }, ModalityState.any())
        }
    }

    /** The chosen device UDID — the selected dropdown item or a manually typed value. */
    private fun selectedUdid(): String =
        (udidCombo.editor.item ?: udidCombo.selectedItem)?.toString()?.trim().orEmpty()

    private fun comboBox(vararg items: String): ComboBox<String> = ComboBox(items.toList().toTypedArray())

    /** Widen the dialog when a hint set after it opened no longer fits, up to 90% of the screen
     *  (it must never be pushed off it); never shrinks it (the user may have resized it). Height
     *  is the collapsible group's job (packWindowHeight). */
    private fun growToFit() {
        val window = window ?: return
        val width = cappedDialogWidth(window.preferredSize.width, ScreenUtil.getScreenRectangle(window).width)
        if (width > window.width) window.setSize(width, window.height)
    }

    private fun hintLabel(): JBLabel = JBLabel().apply {
        componentStyle = UIUtil.ComponentStyle.SMALL
        fontColor = UIUtil.FontColor.BRIGHTER
    }

    /** Repopulate the Framework list for the current language, dropping frameworks
     *  that don't apply to the current platform (Espresso is Android-only). Keeps
     *  the prior selection when it's still valid. */
    private fun reloadFrameworks() {
        val language = languageCombo.selectedItem as String
        val platform = platformCombo.selectedItem as String
        val previous = frameworkCombo.selectedItem as String?
        frameworkCombo.removeAllItems()
        for ((label, target) in frameworksByLanguage.getValue(language)) {
            if (platform == "ios" && target == "kotlin_espresso") continue // Android-only
            frameworkCombo.addItem(label)
        }
        if (previous != null && (0 until frameworkCombo.itemCount).any { frameworkCombo.getItemAt(it) == previous }) {
            frameworkCombo.selectedItem = previous
        }
    }

    /** iOS always drives via Appium/XCUITest, so the Android backend choice is
     *  irrelevant there — force Appium and disable it. */
    private fun applyPlatform() {
        val ios = platformCombo.selectedItem == "ios"
        if (ios) driverCombo.selectedItem = "appium"
        driverCombo.isEnabled = !ios
    }

    override fun createCenterPanel(): JComponent {
        // One Kotlin UI DSL panel for the whole form: the essentials up top, then Advanced as
        // a collapsibleGroup that starts collapsed. packWindowHeight re-packs the dialog height
        // on every toggle: without it, collapsing Advanced left the dialog at its expanded
        // height (taller than the IDE window) with a large empty area under the group.
        val form = panel {
            row {
                cell(detectButton)
                cell(detectStatus)
            }
            row { cell(crossPlatformCheck) }
            row { cell(generateAllCheck) }
            row("App package / bundle id:") { cell(packageField) }
            row("Platform:") { cell(platformCombo) }
            row("Device:") {
                cell(udidCombo)
                cell(deviceHint)
            }
            row("Language / target:") { cell(languageCombo) }
            row("Framework:") { cell(frameworkCombo) }
            row("Output directory:") { cell(outputField).columns(COLUMNS_LARGE) }
            row { cell(newProjectCheck) }
            collapsibleGroup("Advanced") {
                row("Android backend:") { cell(driverCombo) }
                row("Appium server:") { cell(serverField) }
                row("iOS launch args (space-separated):") { cell(launchArgsField) }
                separator()
                row("Login username (optional):") { cell(loginUserField) }
                row("Login password:") {
                    cell(loginPassField)
                        .comment("Use a test account: the sign-in values are written to the kit's .env for its tests.")
                }
                row("Login submit button:") { cell(loginSubmitField) }
                row("2FA secret (optional):") {
                    cell(otpSecretField)
                        .comment(
                            "Base32 TOTP secret from the authenticator enrolment. The code is computed " +
                                "on this machine; the secret goes to the kit's .env, for its tests.",
                        )
                }
                row("2FA submit button:") { cell(otpSubmitField) }
                separator()
                row("Install build first (.apk / .app):") { cell(buildPathField).columns(COLUMNS_LARGE) }
                row { cell(uninstallAfterCheck) }
                row { cell(fuzzCheck) }
                separator()
                row("Max crawl steps:") { cell(maxStepsField) }
                row("Max crawl depth:") { cell(maxDepthField) }
            }.apply {
                expanded = false
                packWindowHeight = true
            }
        }
        // Expanded Advanced is taller than a laptop screen: scroll the form past a share of the
        // screen height instead of growing the dialog off-screen.
        return object : JBScrollPane(form) {
            override fun getPreferredSize(): Dimension {
                val preferred = super.getPreferredSize()
                val screen = if (isShowing) ScreenUtil.getScreenRectangle(this) else ScreenUtil.getMainScreenBounds()
                val height = cappedFormHeight(preferred.height, screen.height)
                if (height == preferred.height) return preferred
                // Room for the vertical scrollbar, so capping the height never clips the width.
                return Dimension(preferred.width + verticalScrollBar.preferredSize.width, height)
            }
        }.apply {
            border = JBUI.Borders.empty()
            horizontalScrollBarPolicy = ScrollPaneConstants.HORIZONTAL_SCROLLBAR_NEVER
        }
    }

    override fun doValidate(): ValidationInfo? {
        if (packageField.text.isNullOrBlank()) {
            return ValidationInfo("App package / bundle id is required", packageField)
        }
        // A known device must match the chosen platform — an Android crawl can't drive an iOS
        // device. Only enforced for a device the engine listed; a hand-typed UDID has no platform.
        val platform = platformCombo.selectedItem as String
        val devicePlatform = devicePlatforms[selectedUdid()]
        if (devicePlatform != null && devicePlatform != platform) {
            return ValidationInfo("That device is $devicePlatform, but the platform is set to $platform", udidCombo)
        }
        // "Generate all" runs kit/generateMany, which has no install or cleanup step: the
        // action's install → crawl → uninstall orchestration belongs to the single-app path
        // only. Say so here rather than dropping the options silently — "Detect in another
        // folder…" fills the build path, so the combination is one click away, and the crawls
        // would then run against whatever build already happens to be on each device.
        if (crossPlatformCheck.isVisible && crossPlatformCheck.isSelected) {
            CROSS_PLATFORM_UNSUPPORTED[selectedTarget()]?.let { return ValidationInfo(it, frameworkCombo) }
            if (buildPathField.text.isNotBlank()) {
                return ValidationInfo(
                    "\"Install build first\" isn't supported with one suite for Android + iOS — install " +
                        "both builds yourself, or clear this field",
                    buildPathField,
                )
            }
            if (uninstallAfterCheck.isSelected) {
                return ValidationInfo(
                    "\"Uninstall the app after crawling\" isn't supported with one suite for Android + iOS",
                    uninstallAfterCheck,
                )
            }
        }
        if (generateAllCheck.isVisible && generateAllCheck.isSelected && !crossPlatformSelected()) {
            if (buildPathField.text.isNotBlank()) {
                return ValidationInfo(
                    "\"Install build first\" isn't supported with \"Generate all detected apps\" — " +
                        "install the builds yourself, or clear this field",
                    buildPathField,
                )
            }
            if (uninstallAfterCheck.isSelected) {
                return ValidationInfo(
                    "\"Uninstall the app after crawling\" isn't supported with \"Generate all detected apps\"",
                    uninstallAfterCheck,
                )
            }
            // One form, apps of both platforms: the chosen framework has to run on every one
            // of them. The Framework list only hides Espresso when the *form's* platform is
            // iOS, so android+Espresso+"generate all" used to emit androidx.test sources for
            // the iOS bundle too — a kit that can never compile.
            multiAppTargetError(selectedTarget(), detectedApps.mapNotNull { it.get("platform")?.asString })?.let {
                return ValidationInfo(it, frameworkCombo)
            }
        }
        // Reject garbage in the crawl limits instead of silently coercing it to the default.
        positiveIntError(maxStepsField, "Max crawl steps")?.let { return it }
        positiveIntError(maxDepthField, "Max crawl depth")?.let { return it }
        return null
    }

    /** [ValidationInfo] when [field] holds something other than a positive whole number, else
     *  null. Blank is allowed — an empty field falls back to the default in [params]. */
    private fun positiveIntError(field: JBTextField, label: String): ValidationInfo? {
        val text = field.text.trim()
        if (text.isEmpty()) return null
        val n = text.toIntOrNull()
        return if (n == null || n <= 0) ValidationInfo("$label should be a positive whole number", field) else null
    }

    /** The collected config, ready to send as `kit/generate` params. */
    private fun resolveOutput(out: String): String = resolveOutputPath(out, project.basePath)

    companion object {
        /** What the user sees for a platform / backend / language id. The combos keep the ids
         *  (they are kit/generate params); "csharp" and "ios" are not names to show anyone. */
        private val DISPLAY_LABELS = mapOf(
            "android" to "Android",
            "ios" to "iOS",
            "adb" to "adb",
            "appium" to "Appium",
            "auto" to "Auto (from the project)",
            "python" to "Python",
            "java" to "Java",
            "kotlin" to "Kotlin",
            "javascript" to "JavaScript",
            "csharp" to "C#",
            "maestro" to "Maestro",
        )

        /** The display label for an id; an unknown id is shown as is. */
        fun displayLabel(id: String): String = DISPLAY_LABELS[id] ?: id

        /** A combo renderer that shows [displayLabel] of each item's id. */
        fun <T> labelRenderer(id: (T) -> String): SimpleListCellRenderer<T> = object : SimpleListCellRenderer<T>() {
            override fun customize(list: JList<out T>, value: T?, index: Int, selected: Boolean, hasFocus: Boolean) {
                text = value?.let { displayLabel(id(it)) } ?: ""
            }
        }

        /** The Language entry for a stored preference. Assigning a value the combo's model
         *  doesn't hold is a silent no-op that leaves whatever was showing, so the mapping must be
         *  total: a settings file from an older build can still carry SWIFT or GO, neither of
         *  which has a codegen target, and those land on the default rather than on nothing.
         *  AUTO (no stored choice) follows the project: Kotlin when its root has a
         *  build.gradle.kts, else Python. */
        fun dialogLanguage(language: MTRSettings.Language, basePath: String?): String = when (language) {
            MTRSettings.Language.JAVA -> "java"
            MTRSettings.Language.KOTLIN -> "kotlin"
            MTRSettings.Language.JAVASCRIPT, MTRSettings.Language.TYPESCRIPT -> "javascript"
            MTRSettings.Language.CSHARP -> "csharp"
            MTRSettings.Language.MAESTRO -> "maestro"
            MTRSettings.Language.AUTO ->
                if (basePath != null && File(basePath, "build.gradle.kts").isFile) "kotlin" else "python"
            else -> "python"
        }

        /** The device to select after the list (re)loads: the one the user already picked or
         *  typed, else the first running device of [platform], else none (""). [devices] are
         *  (id, platform) pairs. */
        fun chooseDevice(previous: String, devices: List<Pair<String, String>>, platform: String): String {
            if (previous.isNotBlank()) return previous
            return devices.firstOrNull { it.second == platform }?.first ?: ""
        }

        /** The device to keep once the platform is [platform]: a listed device of another platform
         *  is swapped for the first listed device of [platform], or none ("" — Generate boots one).
         *  A device of [platform], or a hand-typed serial the engine didn't list, is kept. */
        fun reconcileDevice(selected: String, devices: List<Pair<String, String>>, platform: String): String {
            val listedPlatform = devices.firstOrNull { it.first == selected }?.second ?: return selected
            return if (listedPlatform == platform) selected else chooseDevice("", devices, platform)
        }

        /** The build a detected app puts in "Install build first", or null to leave the field as
         *  is. Only an explicit "Detect in another folder…" fills it: on open, the field sits in the
         *  collapsed Advanced group, and a build filled there unseen made Generate install whatever
         *  APK the project last built over the app on the device. */
        fun detectedBuild(app: JsonObject, onOpen: Boolean): String? {
            if (onOpen) return null
            val build = app.get("build_path") ?: return null
            return if (build.isJsonNull) null else build.asString
        }

        /** Which of several detected apps fills the form on open: the first on the form's
         *  platform, else the first. No chooser pops up unasked; "Detect in another folder…"
         *  keeps the explicit pick. [apps] is never empty. */
        fun preferredApp(apps: List<JsonObject>, platform: String): JsonObject =
            apps.firstOrNull { it.get("platform")?.asString == platform } ?: apps.first()

        private fun appLabel(app: JsonObject): String =
            "${app.get("package")?.asString} (${displayLabel(app.get("platform")?.asString ?: "")})"

        /** The one-line status for the on-open detection of the project. Past two apps it only
         *  counts them — a workspace folder can hold dozens, and listing them all on one line
         *  widened the dialog off the screen; [detectTooltip] carries the list. */
        fun detectSummary(apps: List<JsonObject>): String = when (apps.size) {
            0 -> "No Android or iOS app found in this project — enter the package id"
            1 -> "Detected ${appLabel(apps[0])} in this project"
            2 -> "2 apps detected in this project: ${apps.joinToString(", ") { appLabel(it) }}"
            else -> "${apps.size} apps detected in this project — hover to see them"
        }

        /** The status tooltip: every detected app, one per line, when [detectSummary] only counts
         *  them; else null. */
        fun detectTooltip(apps: List<JsonObject>): String? {
            if (apps.size <= 2) return null
            return apps.joinToString("<br>", "<html>", "</html>") { StringUtil.escapeXmlEntities(appLabel(it)) }
        }

        /** The dialog's width when it grows to fit: its preferred width, capped to 90% of the
         *  screen so it is never pushed off it (the form doesn't scroll sideways). */
        fun cappedDialogWidth(preferred: Int, screenWidth: Int): Int = minOf(preferred, screenWidth * 9 / 10)

        /** The form's height in the dialog: its preferred height, capped to 70% of the screen
         *  so the title bar and the OK/Cancel row still fit; beyond that the form scrolls. */
        fun cappedFormHeight(preferred: Int, screenHeight: Int): Int = minOf(preferred, screenHeight * 7 / 10)

        /** Codegen targets that only produce runnable tests on one platform. Espresso is an
         *  Android instrumentation runner; its emitter happily writes androidx.test sources
         *  for an iOS bundle id, so the pairing has to be rejected here. */
        private val PLATFORM_ONLY_TARGETS = mapOf("kotlin_espresso" to "android")

        /** The gate-passing waypoints for a crawl, in the order the crawler must pass them.
         *
         *  A password gate is one screen; a banking app puts a one-time code behind it, so a
         *  crawl that can only pass the password stops one screen short of the app. The
         *  crawler chains waypoints, passing each screen in turn, so the OTP is a SECOND
         *  entry rather than part of the first.
         *
         *  Empty when there is no username: with no credentials there is no gate to pass. */
        fun buildGates(
            loginUser: String,
            loginPass: String,
            loginSubmit: String,
            otpSecret: String,
            otpSubmit: String,
        ): List<Map<String, Any>> {
            if (loginUser.isEmpty()) return emptyList()
            val gates = mutableListOf<Map<String, Any>>(
                mapOf(
                    "when" to mapOf("has_input" to true),
                    "action" to "fill",
                    "data" to mapOf(
                        "fields" to mapOf("user" to loginUser, "password" to loginPass),
                        "submit" to loginSubmit.ifEmpty { "log in" },
                    ),
                ),
            )
            if (otpSecret.isNotEmpty()) {
                gates.add(
                    mapOf(
                        "when" to mapOf("has_input" to true),
                        "action" to "totp",
                        "data" to mapOf("secret" to otpSecret, "submit" to otpSubmit.ifEmpty { "verify" }),
                    ),
                )
            }
            return gates
        }

        /** Resolve a relative output dir against the project root, so the kit lands where the
         *  user can find it — not in the IDE's working directory (which for a GUI launch is `/`
         *  or the install dir), where the engine would either fail mkdir or hide the result.
         *  An absolute path, or a relative one with no project root, is returned unchanged. */
        fun resolveOutputPath(out: String, basePath: String?): String {
            if (File(out).isAbsolute || basePath == null) return out
            return File(basePath, out).path
        }

        /** Why [target] can't be used for a "generate all" run over [platforms], or null when
         *  it runs on all of them. "Generate all" applies the one selected framework to every
         *  detected app, so a platform-only target is a hard mismatch, not a preference. */
        /** Targets that cannot be ONE suite for both platforms, and why. */
        val CROSS_PLATFORM_UNSUPPORTED = mapOf(
            "kotlin_espresso" to "Espresso runs on Android only — pick another framework for one suite for Android + iOS",
            "maestro" to "Maestro flows are written per platform — pick another framework for one suite for Android + iOS",
        )

        fun multiAppTargetError(target: String, platforms: Collection<String>): String? {
            val only = PLATFORM_ONLY_TARGETS[target] ?: return null
            val foreign = platforms.filter { it != only }.distinct()
            if (foreign.isEmpty()) return null
            return "The selected framework is $only-only, but the detected apps include " +
                "${foreign.joinToString("/")} — pick a framework that runs on both, or clear " +
                "\"Generate all detected apps\""
        }
    }

    fun params(): Map<String, Any> {
        val params = LinkedHashMap<String, Any>()
        params["package"] = packageField.text.trim()
        params["platform"] = platformCombo.selectedItem as String
        params["driver"] = driverCombo.selectedItem as String
        params["targets"] = listOf(selectedTarget())
        params["output"] = resolveOutput(outputField.text.trim().ifEmpty { "mobile-tests" })
        params["scaffold"] = newProjectCheck.isSelected
        params["fuzz"] = fuzzCheck.isSelected  // opt-in: adversarial-input tests per form
        params["server"] = serverField.text.trim()
        selectedUdid().takeIf { it.isNotBlank() }?.let { params["udid"] = it }
        params["max_steps"] = maxStepsField.text.trim().toIntOrNull() ?: 40
        params["max_depth"] = maxDepthField.text.trim().toIntOrNull() ?: 8
        // iOS launch arguments (e.g. -MyAppStartUnlocked 1) — passed to the app on
        // start so the crawl begins past a gate. The engine reads them as
        // `process_args` (see pipeline._make_driver).
        val launchArgs = launchArgsField.text.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
        if (launchArgs.isNotEmpty()) params["process_args"] = launchArgs
        // Login waypoint: when the crawl first hits a screen with inputs, fill the
        // username/password and tap the submit — so it can pass the sign-in gate and
        // map the app behind it. The engine reads `waypoints` (framework.crawler.
        // waypoints); the plugin only reads the password here to build the param and keeps none
        // of it — the engine writes the values to the kit's `.env` for its tests.
        val loginUser = loginUserField.text.trim()
        if (loginUser.isNotEmpty()) {
            val loginPass = String(loginPassField.password)
            val submit = loginSubmitField.text.trim().ifEmpty { "log in" }
            params["waypoints"] = buildGates(
                loginUser,
                loginPass,
                submit,
                String(otpSecretField.password).trim(),
                otpSubmitField.text.trim(),
            )
        }
        return params
    }

    /** The codegen target for the selected language + framework — always a valid
     *  pairing because the Framework list only offers that language's frameworks. */
    private fun selectedTarget(): String {
        val language = languageCombo.selectedItem as String
        val frameworks = frameworksByLanguage.getValue(language)
        val label = frameworkCombo.selectedItem as String?
        return frameworks.firstOrNull { it.first == label }?.second ?: frameworks.first().second
    }

    /** A build (.apk / .app) to install on the device before crawling, or "" for none. */
    fun buildPathToInstall(): String = buildPathField.text.trim()

    /** Whether to uninstall the app once the crawl finishes (install → crawl → cleanup). */
    fun uninstallAfter(): Boolean = uninstallAfterCheck.isSelected

    /** The device the build installs on / the app uninstalls from — the Appium UDID, or "" if unset. */
    fun deviceId(): String = selectedUdid()

    /** When "generate all detected apps" is on, a kit/generate config per detected app —
     *  each with its own package/platform, a device of that platform, and its own output
     *  subdir — sharing the stack/output/budget/login from the form. Empty otherwise (the
     *  caller then does the normal single-app generate). */
    private fun crossPlatformSelected() = crossPlatformCheck.isVisible && crossPlatformCheck.isSelected

    /** When "one suite for Android + iOS" is on, the kit/generate config of the project's
     *  Android app and of its iOS app — each on a device of its platform — sharing the form's
     *  stack, output and budget (the engine writes ONE kit into that output). Empty otherwise. */
    fun crossPlatformConfigs(): List<Map<String, Any>> {
        if (!crossPlatformSelected()) return emptyList()
        val base = params()
        return listOf("android", "ios").mapNotNull { platform ->
            val app = detectedApps.firstOrNull { it.get("platform")?.asString == platform } ?: return@mapNotNull null
            val cfg = LinkedHashMap(base)
            cfg["package"] = app.get("package")?.asString ?: ""
            cfg["platform"] = platform
            val device = devicePlatforms.entries.firstOrNull { it.value == platform }?.key
            if (device != null) cfg["udid"] = device else cfg.remove("udid")
            cfg
        }
    }

    fun multiAppConfigs(): List<Map<String, Any>> {
        if (!generateAllCheck.isVisible || !generateAllCheck.isSelected || detectedApps.size < 2) return emptyList()
        if (crossPlatformSelected()) return emptyList()
        val base = params()
        val baseOutput = (base["output"] as? String) ?: "mobile-tests"
        // Hand each app a DISTINCT device of its platform — two Android apps crawled in
        // parallel on the same emulator would fight over one Appium session. Devices are
        // consumed as assigned; an app with none left is emitted without a udid, and the
        // engine's auto-boot/degrade handles it (better serialized than colliding).
        val freeByPlatform: MutableMap<String, ArrayDeque<String>> = HashMap()
        for ((udid, platform) in devicePlatforms) {
            freeByPlatform.getOrPut(platform) { ArrayDeque() }.add(udid)
        }
        return detectedApps.map { app ->
            val pkg = app.get("package")?.asString ?: ""
            val platform = app.get("platform")?.asString ?: "android"
            val cfg = LinkedHashMap(base)
            cfg["package"] = pkg
            cfg["platform"] = platform
            cfg["output"] = "$baseOutput/$pkg"
            val device = freeByPlatform[platform]?.removeFirstOrNull()
            if (device != null) cfg["udid"] = device else cfg.remove("udid")
            cfg
        }
    }

    /** The app package / bundle id — the uninstall target. */
    fun appPackage(): String = packageField.text.trim()

    /** The target platform (android / ios) for install / uninstall RPCs. */
    fun platform(): String = platformCombo.selectedItem as String
}
