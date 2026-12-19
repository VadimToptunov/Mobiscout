package com.mobiletest.recorder.ui.panels

import com.google.gson.JsonObject
import com.intellij.icons.AllIcons
import com.intellij.openapi.actionSystem.ActionManager
import com.intellij.openapi.actionSystem.ActionPlaces
import com.intellij.openapi.actionSystem.ActionUpdateThread
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.DefaultActionGroup
import com.intellij.openapi.actionSystem.ToggleAction
import com.intellij.openapi.Disposable
import com.intellij.openapi.project.Project
import com.intellij.ui.JBColor
import com.intellij.ui.components.JBScrollPane
import com.intellij.ui.components.JBTextField
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.ui.DeviceItem
import com.mobiletest.recorder.ui.DeviceList
import com.mobiletest.recorder.ui.MtrColors
import com.mobiletest.recorder.ui.Notifier
import java.awt.*
import java.awt.event.ComponentAdapter
import java.awt.event.ComponentEvent
import java.awt.event.MouseAdapter
import java.awt.event.MouseEvent
import java.awt.image.BufferedImage
import java.io.ByteArrayInputStream
import java.util.Base64
import javax.imageio.ImageIO
import javax.swing.*

class ScreenPanel(
    private val project: Project,
    private val daemonService: MTRDaemonService
) : Disposable {
    private val panel = JPanel(BorderLayout())
    private var currentSessionId: String? = null
    private var currentImage: BufferedImage? = null
    private var currentDeviceId: String? = null

    // "Live" auto-refresh: a repeating timer that re-captures while a session is active.
    private var live = false
    private var liveTimer: Timer? = null

    // A capture is in flight — the Live timer skips a tick rather than piling SwingWorkers up
    // faster than the daemon (which serves screenshots serially) can answer them.
    private var capturing = false

    // The engine stopping/crashing invalidates any live session — clear it so the mirror
    // and the Live toggle don't keep firing against a dead session. The engine coming up fills
    // the device list, which was empty when loaded before then. Removed in dispose().
    private val engineStateListener: (Boolean) -> Unit = { running ->
        if (running) {
            javax.swing.SwingUtilities.invokeLater { loadDevices() }
        } else {
            javax.swing.SwingUtilities.invokeLater {
                currentSessionId = null
                currentImage = null
                setLive(false)
                imagePanel.repaint()
            }
        }
    }

    // The daemon runs a fail-fast preflight on session/start and returns an
    // actionable JSON-RPC error (e.g. the ANDROID_HOME fix) — surface it verbatim
    // instead of a generic "failed" message.
    private var lastStartError: String? = null

    // App under test + Appium server for the session — iOS needs a bundle id to
    // open an Appium session; both are harmless on Android.
    private val appField = JBTextField(16)
    private val serverField = JBTextField("http://localhost:4723", 16)
    private val launchArgsField = JBTextField(14)

    // The device to mirror. A field (not a local) so the toolbar actions can read the
    // selection in their update() to enable/disable themselves.
    private val deviceCombo = JComboBox<DeviceItem>()

    // Scrollable so it always matches the viewport in BOTH axes: paintComponent scales the
    // frame to fit width×height, so tracking the viewport lets the mirror shrink to fit a short
    // or narrow tool window instead of pinning 400×800 and showing scrollbars.
    private val imagePanel = object : JPanel(), Scrollable {
        override fun getPreferredScrollableViewportSize(): Dimension = preferredSize
        override fun getScrollableUnitIncrement(r: Rectangle, orientation: Int, direction: Int) = 16
        override fun getScrollableBlockIncrement(r: Rectangle, orientation: Int, direction: Int) = 64
        override fun getScrollableTracksViewportWidth() = true
        override fun getScrollableTracksViewportHeight() = true

        override fun paintComponent(g: Graphics) {
            super.paintComponent(g)
            currentImage?.let { img ->
                val g2d = g as Graphics2D
                g2d.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR)
                // The SAME fit the click handler maps taps through, so the drawn frame and the
                // tap target can't drift apart.
                val fit = fitImage(img, width, height)
                g2d.drawImage(img, fit.offsetX, fit.offsetY, fit.width, fit.height, null)
            }
            if (currentImage == null) {
                // Empty state: guide the user instead of showing a blank dark panel.
                val g2d = g as Graphics2D
                g2d.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON)
                g2d.color = MtrColors.idle
                val msg = "Load a device and Start Session to mirror the screen"
                val fm = g2d.fontMetrics
                g2d.drawString(msg, (width - fm.stringWidth(msg)) / 2, height / 2)
            }
        }
    }
    
    init {
        daemonService.addStateListener(engineStateListener)
        imagePanel.background = JBColor(0x2B2B2B, 0x1E1E1E)
        imagePanel.preferredSize = Dimension(400, 800)
        
        // Handle clicks on image
        imagePanel.addMouseListener(object : MouseAdapter() {
            override fun mouseClicked(e: MouseEvent) {
                val img = currentImage
                if (img != null && currentSessionId != null) {
                    // Map the click back to device pixels through the same fit paintComponent draws.
                    val fit = fitImage(img, imagePanel.width, imagePanel.height)
                    val deviceX = ((e.x - fit.offsetX) / fit.scale).toInt()
                    val deviceY = ((e.y - fit.offsetY) / fit.scale).toInt()
                    if (deviceX >= 0 && deviceY >= 0 && deviceX < img.width && deviceY < img.height) {
                        performTap(deviceX, deviceY)
                    }
                }
            }
        })
        
        val scrollPane = JBScrollPane(imagePanel)

        // Native ActionToolbar for the actions; the input fields (device, app, server,
        // launch args) sit alongside it — those can't live inside an ActionToolbar. Action
        // enablement derives from the live session state via update(), so there's no manual
        // button toggling to keep in sync.
        val actions = DefaultActionGroup().apply {
            add(LoadDevicesAction())
            add(StartSessionAction())
            add(StopSessionAction())
            add(CaptureAction())
            add(RefreshAction())
            add(LiveToggleAction())
        }
        val actionToolbar = ActionManager.getInstance()
            .createActionToolbar(ActionPlaces.TOOLWINDOW_CONTENT, actions, true)
        actionToolbar.targetComponent = panel

        val toolbar = JPanel()
        toolbar.layout = BoxLayout(toolbar, BoxLayout.X_AXIS)
        toolbar.add(JLabel("Device:"))
        toolbar.add(Box.createHorizontalStrut(5))
        toolbar.add(deviceCombo)
        toolbar.add(Box.createHorizontalStrut(8))
        toolbar.add(JLabel("App:"))
        toolbar.add(appField)
        toolbar.add(Box.createHorizontalStrut(5))
        toolbar.add(JLabel("Server:"))
        toolbar.add(serverField)
        toolbar.add(Box.createHorizontalStrut(5))
        toolbar.add(JLabel("Launch args:"))
        toolbar.add(launchArgsField)
        toolbar.add(Box.createHorizontalStrut(8))
        toolbar.add(actionToolbar.component)
        toolbar.add(Box.createHorizontalGlue())

        panel.add(toolbar, BorderLayout.NORTH)
        panel.add(scrollPane, BorderLayout.CENTER)

        // Opening the Screen tab loads the devices when the list is still empty — the engine may
        // already be running (no start event to catch), and the ⟳ was the only other way.
        panel.addComponentListener(object : ComponentAdapter() {
            override fun componentShown(e: ComponentEvent) {
                if (deviceCombo.itemCount == 0) loadDevices()
            }
        })
    }

    private inner class LoadDevicesAction :
        AnAction("Load Devices", "Reload the running devices", AllIcons.Actions.Refresh) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun actionPerformed(e: AnActionEvent) = loadDevices()
    }

    private inner class StartSessionAction :
        AnAction("Start Session", "Start mirroring the selected device", AllIcons.Actions.Execute) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            // A session needs a device, and only one at a time. iOS also needs the app's bundle
            // id: without one the daemon opens the Appium session against an empty bundle, which
            // still "starts" (the mirror keeps working because screenshots go through simctl) but
            // fails on the first tap. Don't offer a start that can't act.
            val device = deviceCombo.selectedItem as? DeviceItem
            val needsBundleId =
                device != null && device.platform.equals("ios", ignoreCase = true) && appField.text.isBlank()
            e.presentation.isEnabled = currentSessionId == null && device != null && !needsBundleId
            e.presentation.description = if (needsBundleId) {
                "Enter the app's bundle id to start an iOS session"
            } else {
                "Start mirroring the selected device"
            }
        }

        override fun actionPerformed(e: AnActionEvent) {
            // Snapshot the input fields on the EDT — reading Swing text from the background
            // worker below is a threading violation and can pick up mid-edit text.
            (deviceCombo.selectedItem as? DeviceItem)?.let {
                startSession(it, appField.text.trim(), serverField.text.trim(), launchArgsField.text.trim())
            }
        }
    }

    private inner class StopSessionAction :
        AnAction("Stop Session", "Stop mirroring", AllIcons.Actions.Suspend) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = currentSessionId != null
        }

        override fun actionPerformed(e: AnActionEvent) = stopSession()
    }

    private inner class CaptureAction :
        AnAction("Capture Screen", "Capture the current screen", AllIcons.Actions.Dump) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = currentSessionId != null
        }

        override fun actionPerformed(e: AnActionEvent) = captureScreen()
    }

    private inner class RefreshAction :
        AnAction("Refresh", "Re-capture the current screen", AllIcons.Actions.Refresh) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = currentSessionId != null
        }

        override fun actionPerformed(e: AnActionEvent) = captureScreen()
    }

    /** Toggle continuous mirroring: while on (and a session is live), a timer re-captures
     *  every [LIVE_REFRESH_MS]. The dead "screenshot refresh interval" setting was removed in
     *  the settings cleanup; this is the capability it had promised, built for real. */
    private inner class LiveToggleAction :
        ToggleAction("Live", "Auto-refresh the mirror while a session is active", AllIcons.Actions.Refresh) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            super.update(e)
            val hasSession = currentSessionId != null
            e.presentation.isEnabled = hasSession
            if (!hasSession && live) setLive(false) // a session that ended drops Live
        }

        override fun isSelected(e: AnActionEvent): Boolean = live
        override fun setSelected(e: AnActionEvent, state: Boolean) = setLive(state)
    }

    /** Start/stop the auto-refresh timer, keeping [live] in sync. */
    private fun setLive(on: Boolean) {
        live = on
        liveTimer?.stop()
        liveTimer = null
        if (on && currentSessionId != null) {
            liveTimer = Timer(LIVE_REFRESH_MS) {
                if (currentSessionId == null) setLive(false) else captureScreen()
            }.apply { isRepeats = true; start() }
        }
    }

    private fun loadDevices() = DeviceList.populateCombo(deviceCombo)

    /** How the device frame scales to fit an [areaW]×[areaH] viewport, and where it sits — the
     *  one computation paintComponent (to draw) and the click handler (to map a tap back to
     *  device pixels) share, so the drawn frame and the tap target never drift. */
    private class Fit(val scale: Double, val offsetX: Int, val offsetY: Int, val width: Int, val height: Int)

    private fun fitImage(img: BufferedImage, areaW: Int, areaH: Int): Fit {
        val scale = minOf(areaW.toDouble() / img.width, areaH.toDouble() / img.height)
        val w = (img.width * scale).toInt()
        val h = (img.height * scale).toInt()
        return Fit(scale, (areaW - w) / 2, (areaH - h) / 2, w, h)
    }

    private fun startSession(device: DeviceItem, appId: String, server: String, launchArgsText: String) {
        (object : SwingWorker<String?, Void>() {
            override fun doInBackground(): String? {
                try {
                    val deviceId = device.id
                    currentDeviceId = deviceId

                    // Give the daemon what it needs to open the right driver: the
                    // platform (adb vs Appium), and for iOS the app bundle id, the
                    // Appium server, and any launch args to start past a gate.
                    val launchArgs = launchArgsText.split(Regex("\\s+")).filter { it.isNotEmpty() }
                    val params = buildMap {
                        put("device_id", deviceId)
                        put("backend", "appium")
                        put("platform", device.platform)
                        if (appId.isNotBlank()) put("bundle_id", appId)
                        if (server.isNotBlank()) put("server", server)
                        if (launchArgs.isNotEmpty()) put("launch_args", launchArgs)
                    }
                    lastStartError = null
                    val client = daemonService.getClient()
                    val response = client?.call("session/start", params)
                    return response?.getResultOrThrow()?.get("session_id")?.asString
                } catch (e: Exception) {
                    lastStartError = e.message ?: e.toString()
                    return null
                }
            }
            
            override fun done() {
                val sessionId = get()
                if (sessionId != null) {
                    currentSessionId = sessionId
                    // The toolbar actions enable/disable themselves off currentSessionId.
                    captureScreen() // auto-capture the first screenshot
                } else {
                    // The daemon's preflight returns an actionable, often multi-line message
                    // (e.g. the ANDROID_HOME fix). Show it as a non-modal balloon — the full
                    // text stays readable/copyable in the Event Log — instead of a modal
                    // JOptionPane that freezes the whole IDE until dismissed.
                    Notifier.error(project, "Could not start session", lastStartError ?: "Failed to start session")
                }
            }
        }).execute()
    }
    
    private fun stopSession() {
        currentSessionId?.let { sessionId ->
            (object : SwingWorker<Void?, Void>() {
                override fun doInBackground(): Void? {
                    try {
                        val params = mapOf("session_id" to sessionId)
                        daemonService.getClient()?.call("session/stop", params)
                    } catch (e: Exception) {
                        // Ignore
                    }
                    return null
                }

                override fun done() {
                    // Clearing currentSessionId flips the toolbar actions back via update().
                    currentSessionId = null
                    currentImage = null
                    imagePanel.repaint()
                    setLive(false) // no session → stop auto-refresh
                }
            }).execute()
        }
    }
    
    private fun captureScreen() {
        val sessionId = currentSessionId ?: return
        // A capture is already in flight — skip this tick rather than stacking SwingWorkers
        // faster than the daemon (which serves screenshots serially) can answer. Without this a
        // slow device makes the Live timer queue captures unboundedly.
        if (capturing) return
        capturing = true
        (object : SwingWorker<BufferedImage?, Void>() {
            private var error: String? = null

            override fun doInBackground(): BufferedImage? {
                return try {
                    val result = daemonService.getScreenshot(sessionId, "png")
                    val base64Data = result?.get("data")?.asString
                        ?: run { error = "The engine returned no screenshot data."; return null }
                    val imageBytes = Base64.getDecoder().decode(base64Data)
                    ImageIO.read(ByteArrayInputStream(imageBytes))
                } catch (e: Exception) {
                    error = e.message ?: e.toString()
                    null
                }
            }

            override fun done() {
                capturing = false
                val img = get()
                if (img != null) {
                    currentImage = img
                    imagePanel.repaint()
                } else if (live) {
                    // A capture failed while Live was auto-refreshing: stop Live and warn ONCE,
                    // instead of storming the same balloon every LIVE_REFRESH_MS (session died,
                    // engine crashed, device unplugged). The last frame stays on screen.
                    setLive(false)
                    Notifier.warn(project, "Live mirror stopped", error ?: "Couldn't capture the screen.")
                } else {
                    // Manual/first capture: keep the last frame and say (non-modally) what broke.
                    Notifier.warn(project, "Screenshot", error ?: "Couldn't capture the screen.")
                }
            }
        }).execute()
    }
    
    private fun performTap(x: Int, y: Int) {
        val sessionId = currentSessionId ?: return
        (object : SwingWorker<String?, Void>() {
            // Returns an error message, or null on success.
            override fun doInBackground(): String? {
                return try {
                    daemonService.getClient()
                        ?.call("action/tap", mapOf("session_id" to sessionId, "x" to x, "y" to y))
                        ?.getResultOrThrow()
                    // Let the tapped screen settle (a navigation/animation) before re-capturing.
                    Thread.sleep(POST_TAP_SETTLE_MS)
                    null
                } catch (e: Exception) {
                    e.message ?: e.toString()
                }
            }

            override fun done() {
                // A tap that the daemon rejected used to vanish silently; surface it.
                get()?.let { Notifier.warn(project, "Tap failed", it) }
                // Auto-refresh the mirror whether or not the tap succeeded.
                captureScreen()
            }
        }).execute()
    }

    fun getPanel(): JComponent = panel

    /** The id of the live device session, or null if none is started — so a
     *  toolbar action (Capture Screenshot) can act on the same session. */
    fun activeSessionId(): String? = currentSessionId

    override fun dispose() {
        daemonService.removeStateListener(engineStateListener)
        liveTimer?.stop() // don't leave a repeating timer firing after the tool window closes
        liveTimer = null
    }

    companion object {
        /** Pause after a tap so a resulting navigation/animation finishes before we re-capture. */
        private const val POST_TAP_SETTLE_MS = 500L

        /** Auto-refresh cadence for the Live toggle. */
        private const val LIVE_REFRESH_MS = 1500
    }
}
