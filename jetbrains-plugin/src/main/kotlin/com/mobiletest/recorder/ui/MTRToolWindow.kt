package com.mobiletest.recorder.ui

import com.intellij.icons.AllIcons
import com.intellij.openapi.Disposable
import com.intellij.openapi.util.Disposer
import com.intellij.openapi.actionSystem.ActionManager
import com.intellij.openapi.actionSystem.ActionPlaces
import com.intellij.openapi.actionSystem.ActionUpdateThread
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.DefaultActionGroup
import com.intellij.openapi.actionSystem.Separator
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.progress.ProgressIndicator
import com.intellij.openapi.progress.ProgressManager
import com.intellij.openapi.progress.Task
import com.intellij.openapi.project.Project
import com.intellij.ui.components.JBTabbedPane
import com.intellij.util.ui.JBUI
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.services.MTRToolWindowService
import com.mobiletest.recorder.settings.MTRSettings
import com.mobiletest.recorder.ui.panels.DevicesPanel
import com.mobiletest.recorder.ui.panels.InspectorPanel
import com.mobiletest.recorder.ui.panels.LogsPanel
import com.mobiletest.recorder.ui.panels.ProPanel
import com.mobiletest.recorder.ui.panels.ScreenPanel
import java.awt.BorderLayout
import javax.swing.*

class MTRToolWindow(private val project: Project) : Disposable {
    private val daemonService = ApplicationManager.getApplication().getService(MTRDaemonService::class.java)
    private val tabbedPane = JBTabbedPane()
    
    // Panels
    private val devicesPanel = DevicesPanel(project, daemonService)
    private val screenPanel = ScreenPanel(project, daemonService)
    private val inspectorPanel = InspectorPanel(project, daemonService)
    private val logsPanel = LogsPanel(project, daemonService)
    private val proPanel = ProPanel(project, daemonService)
    
    private val mainPanel = JPanel(BorderLayout())

    // Theme-aware status colours shared with the panels (see MtrColors).
    private val runningColor = MtrColors.ready
    private val stoppedColor = MtrColors.idle
    private val statusLabel = JLabel("● Stopped").apply { foreground = stoppedColor }

    // Single source of truth for the daemon state so the toolbar actions can
    // enable/disable themselves in update() and the status label stays in sync.
    private var daemonRunning = false
    private var daemonStarting = false

    // The daemon can be started/stopped from three places (this toolbar, the Tools menu,
    // or an internal failure/crash); subscribe to the service so the dot + action enablement
    // stay honest no matter which one fired. Marshals to the EDT (the service fires on any
    // thread). On start it also refreshes the device list and tier — the engine may have been
    // started from the Tools menu or by GenerateKit's auto-start, where startDaemon() didn't run.
    private val daemonStateListener: (Boolean) -> Unit = { running ->
        ApplicationManager.getApplication().invokeLater {
            daemonStarting = false
            daemonRunning = running
            statusLabel.text = if (running) "● Running" else "● Stopped"
            statusLabel.foreground = if (running) runningColor else stoppedColor
            if (running) {
                devicesPanel.refreshDevices()
                proPanel.refreshTier()
            }
        }
    }

    init {
        daemonService.addStateListener(daemonStateListener)
        // Seed from the actual engine state: the tool window can open onto an engine already
        // started elsewhere (Tools menu, a prior window), so don't default the dot to Stopped.
        daemonRunning = daemonService.isRunning()
        if (daemonRunning) {
            statusLabel.text = "● Running"
            statusLabel.foreground = runningColor
        }
        // The Screen and Logs panels own resources tied to this window (a repeating timer, a
        // daemon notification listener) — dispose them with it so nothing leaks past close.
        Disposer.register(this, screenPanel)
        Disposer.register(this, logsPanel)
        // Publish the panels so toolbar/menu actions (which the platform creates
        // without a panel reference) can drive them — e.g. RefreshDevicesAction.
        project.getService(MTRToolWindowService::class.java).let {
            it.devicesPanel = devicesPanel
            it.screenPanel = screenPanel
        }
        createToolbar()
        createTabs()

        // The engine should just run — start it silently when the tool window opens, so
        // the user never has to "start" anything. A failure here stays quiet (the empty
        // state guides), not a pop-up.
        if (MTRSettings.getInstance().daemonAutoStart) startDaemon(showErrorOnFail = false)
    }

    /** Start the engine in the background and reflect it in the status dot; refresh the
     *  device list and tier on success. Shared by the auto-start on open and the manual
     *  action. No-op if it's already running or starting. */
    private fun startDaemon(showErrorOnFail: Boolean) {
        if (daemonRunning || daemonStarting) return
        daemonStarting = true
        statusLabel.text = "● Starting…"
        statusLabel.foreground = stoppedColor
        // A background task (not a bare SwingWorker) so the FIRST run — which downloads the
        // ~85 MB engine binary — shows real progress in the IDE status bar instead of only a
        // "● Starting…" dot that looks hung on a slow connection.
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Starting the Mobiscout engine", false) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                indicator.text = "Preparing the engine (first run downloads it, ~85 MB)…"
                daemonService.start()
            }

            override fun onFinished() {
                ApplicationManager.getApplication().invokeLater {
                    daemonStarting = false
                    if (daemonService.isRunning()) {
                        daemonRunning = true
                        statusLabel.text = "● Running"
                        statusLabel.foreground = runningColor
                        devicesPanel.refreshDevices()
                        proPanel.refreshTier()
                    } else {
                        statusLabel.text = "● Stopped"
                        statusLabel.foreground = stoppedColor
                        if (showErrorOnFail) {
                            // Report the real cause (missing CLI, download failure, health-check
                            // error), not a blanket "check your internet".
                            Notifier.error(
                                project,
                                "Couldn't start the engine",
                                daemonService.lastStartError ?: "The engine didn't start.",
                                Notifier.retryAction { startDaemon(showErrorOnFail = true) },
                                Notifier.showEngineLogAction(project),
                            )
                        }
                    }
                }
            }
        })
    }
    
    private fun createToolbar() {
        // A native ActionToolbar (icons, tooltips, theme, keyboard) instead of a
        // hand-rolled row of JButtons: it renders like the rest of the IDE and the
        // actions enable/disable themselves via update() off `daemonRunning`.
        val group = DefaultActionGroup().apply {
            // The primary action is the one registered in plugin.xml (also under Tools ▸
            // Mobiscout Framework) — add that instance so the toolbar and the menu are the
            // same action, with its registered text/icon, instead of a forwarder.
            ActionManager.getInstance().getAction("MTR.GenerateKit")?.let { add(it) }
            add(Separator.getInstance())
            add(StartDaemonAction())
            add(StopDaemonAction())
        }
        val actionToolbar = ActionManager.getInstance()
            .createActionToolbar(ActionPlaces.TOOLWINDOW_CONTENT, group, true)
        actionToolbar.targetComponent = mainPanel

        // The live daemon status dot sits at the trailing edge, outside the action
        // group (ActionToolbar hosts actions, not stateful labels).
        val bar = JPanel(BorderLayout()).apply {
            border = JBUI.Borders.empty(2, 4)
            add(actionToolbar.component, BorderLayout.WEST)
            add(statusLabel, BorderLayout.EAST)
        }
        mainPanel.add(bar, BorderLayout.NORTH)
    }

    // Manual restart, for when the auto-start on open didn't catch (offline, then back
    // online). Rarely needed — the engine starts itself.
    private inner class StartDaemonAction : AnAction(
        "Start Engine",
        "Start the Mobiscout engine",
        AllIcons.Actions.Restart,
    ) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = !daemonRunning && !daemonStarting
        }

        override fun actionPerformed(e: AnActionEvent) = startDaemon(showErrorOnFail = true)
    }

    private inner class StopDaemonAction : AnAction(
        "Stop Engine",
        "Stop the Mobiscout engine",
        AllIcons.Actions.Suspend,
    ) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = daemonRunning
        }

        // stopAsync() fires the service state-listener (which updates the dot + daemonRunning)
        // off the EDT — stop() blocks up to ~5s waiting for the process to die.
        override fun actionPerformed(e: AnActionEvent) = daemonService.stopAsync()
    }

    private fun createTabs() {
        // Per-tab icons give the tool window a scannable information architecture
        // instead of a row of bare words.
        tabbedPane.addTab("Devices", AllIcons.Nodes.PpLib, devicesPanel.getPanel())
        tabbedPane.addTab("Screen", AllIcons.Actions.PreviewDetails, screenPanel.getPanel())
        tabbedPane.addTab("Inspector", AllIcons.Toolwindows.ToolWindowStructure, inspectorPanel.getPanel())
        tabbedPane.addTab("Logs", AllIcons.Debugger.Console, logsPanel.getPanel())
        tabbedPane.addTab("PRO", AllIcons.Nodes.Favorite, proPanel.getPanel())

        mainPanel.add(tabbedPane, BorderLayout.CENTER)
    }
    
    fun getContent(): JComponent {
        return mainPanel
    }

    override fun dispose() {
        daemonService.removeStateListener(daemonStateListener)
        // Clear the published references so actions can't drive a disposed panel after close
        // (the KDoc on MTRToolWindowService promises exactly this).
        project.getService(MTRToolWindowService::class.java).let {
            it.devicesPanel = null
            it.screenPanel = null
        }
    }
}
