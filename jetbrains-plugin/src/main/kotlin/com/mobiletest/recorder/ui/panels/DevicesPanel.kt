package com.mobiletest.recorder.ui.panels

import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.intellij.icons.AllIcons
import com.intellij.notification.NotificationAction
import com.intellij.openapi.actionSystem.ActionManager
import com.intellij.openapi.actionSystem.ActionPlaces
import com.intellij.openapi.actionSystem.ActionUpdateThread
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.DefaultActionGroup
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.fileChooser.FileChooser
import com.intellij.openapi.fileChooser.FileChooserDescriptorFactory
import com.intellij.openapi.project.Project
import com.intellij.openapi.ui.popup.JBPopupFactory
import com.intellij.ui.JBColor
import com.intellij.ui.SimpleTextAttributes
import com.intellij.ui.components.JBScrollPane
import com.intellij.ui.table.JBTable
import com.mobiletest.recorder.services.MTRDaemonService
import java.awt.BorderLayout
import java.awt.Component
import javax.swing.*
import javax.swing.table.DefaultTableCellRenderer
import javax.swing.table.DefaultTableModel
import com.mobiletest.recorder.ui.MtrColors
import com.mobiletest.recorder.ui.Notifier

class DevicesPanel(
    private val project: Project,
    private val daemonService: MTRDaemonService
) {
    private val panel = JPanel(BorderLayout())
    private val tableModel = ReadOnlyTableModel(arrayOf("ID", "Name", "Platform", "Status"))
    private val table = JBTable(tableModel)
    
    init {
        // A native ActionToolbar (icons, tooltips, theme) instead of a hand-rolled JButton row.
        // Shutdown/Install enable themselves only when a device row is selected.
        val group = DefaultActionGroup().apply {
            add(RefreshAction())
            add(BootAction())
            add(ShutdownAction())
            add(InstallAction())
        }
        val actionToolbar = ActionManager.getInstance()
            .createActionToolbar(ActionPlaces.TOOLWINDOW_CONTENT, group, true)
        actionToolbar.targetComponent = panel

        // Table
        table.setSelectionMode(ListSelectionModel.SINGLE_SELECTION)

        // Platform glyph (display only — the model keeps the raw "android"/"ios" that
        // install/boot logic reads).
        table.columnModel.getColumn(2).cellRenderer = object : DefaultTableCellRenderer() {
            override fun getTableCellRendererComponent(
                t: JTable, value: Any?, selected: Boolean, focus: Boolean, row: Int, col: Int
            ): Component = super.getTableCellRendererComponent(
                t, platformLabel(value?.toString().orEmpty()), selected, focus, row, col
            )
        }

        // Colour the Status cell so a running device reads at a glance — green when
        // it's ready (booted / online), amber when connected-but-not-ready
        // (offline / unauthorized), grey otherwise.
        table.columnModel.getColumn(3).cellRenderer = object : DefaultTableCellRenderer() {
            override fun getTableCellRendererComponent(
                t: JTable, value: Any?, selected: Boolean, focus: Boolean, row: Int, col: Int
            ): Component {
                val c = super.getTableCellRendererComponent(t, value, selected, focus, row, col)
                if (!selected) c.foreground = statusColor(value?.toString().orEmpty())
                return c
            }
        }

        // Actionable empty state instead of a blank grid: tell the user what to do
        // and give one-click ways to do it (the #1 friction on first run is "I see
        // nothing"). The links appear only while the table is empty.
        table.emptyText.text = "No device connected"
        table.emptyText.appendSecondaryText(
            "Connect a device or boot an emulator.",
            SimpleTextAttributes.GRAYED_ATTRIBUTES,
            null,
        )
        table.emptyText.appendLine("Boot an emulator…", SimpleTextAttributes.LINK_ATTRIBUTES) {
            bootDevice()
        }
        table.emptyText.appendLine("Refresh", SimpleTextAttributes.LINK_ATTRIBUTES) {
            refreshDevices()
        }

        val scrollPane = JBScrollPane(table)

        panel.add(actionToolbar.component, BorderLayout.NORTH)
        panel.add(scrollPane, BorderLayout.CENTER)
    }

    private inner class RefreshAction :
        AnAction("Refresh", "Reload the device list", AllIcons.Actions.Refresh) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun actionPerformed(e: AnActionEvent) = refreshDevices()
    }

    private inner class BootAction :
        AnAction("Boot Device…", "Boot an emulator or simulator", AllIcons.Actions.Execute) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun actionPerformed(e: AnActionEvent) = bootDevice()
    }

    private inner class ShutdownAction :
        AnAction("Shut Down", "Shut down the selected device", AllIcons.Actions.Suspend) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = table.selectedRow >= 0
        }

        override fun actionPerformed(e: AnActionEvent) = shutdownDevice()
    }

    private inner class InstallAction :
        AnAction("Install Build…", "Install a build on the selected device", AllIcons.Actions.Install) {
        override fun getActionUpdateThread() = ActionUpdateThread.EDT
        override fun update(e: AnActionEvent) {
            e.presentation.isEnabled = table.selectedRow >= 0
        }

        override fun actionPerformed(e: AnActionEvent) = installBuild()
    }

    fun refreshDevices() {
        (object : SwingWorker<JsonObject?, Void>() {
            private var error: Exception? = null

            override fun doInBackground(): JsonObject? {
                return try {
                    daemonService.listDevices("all")
                } catch (e: Exception) {
                    error = e
                    null
                }
            }
            
            override fun done() {
                val result = get()
                val failure = error
                when {
                    result != null -> updateTable(result)
                    // null with no error: the engine isn't up — offer to start it right here.
                    failure == null -> Notifier.error(
                        project,
                        "Devices",
                        "The Mobiscout engine isn't running, so devices can't be listed.",
                        startEngineAction(),
                    )
                    else -> Notifier.error(
                        project,
                        "Devices",
                        "Couldn't list devices: ${Notifier.userMessage(failure)}",
                        Notifier.showEngineLogAction(project),
                    )
                }
            }
        }).execute()
    }

    /** Start the engine off the EDT, then list devices; a failed start says why. The tool
     *  window's status dot follows via the service's state listener. */
    private fun startEngineAction(): AnAction =
        NotificationAction.createSimpleExpiring("Start engine") {
            ApplicationManager.getApplication().executeOnPooledThread {
                val started = daemonService.start()
                ApplicationManager.getApplication().invokeLater {
                    if (started) {
                        refreshDevices()
                    } else {
                        Notifier.error(
                            project,
                            "Couldn't start the engine",
                            daemonService.lastStartError ?: "The engine didn't start.",
                            Notifier.showEngineLogAction(project),
                        )
                    }
                }
            }
        }
    
    private fun updateTable(result: JsonObject) {
        tableModel.rowCount = 0

        val devices = result.getAsJsonArray("devices") ?: JsonArray()
        // Show the running/connected devices, running first. Drop the wall of shut-down
        // iOS simulators — those are started from "Boot device…", not this list — so the
        // one device you're actually using isn't buried under 30 idle simulators. Any
        // connected-but-not-ready adb device (offline / unauthorized) still shows.
        val rows = devices.mapNotNull { it.asJsonObject }
            .filter { (it.get("status")?.asString ?: "") != "shutdown" }
            // The engine normalizes adb's raw "device" state to "online" (DeviceManager), so
            // that is the token to match — keying on "device" put every ready Android device
            // in the not-ready bucket, behind the idle simulators.
            .sortedBy { if ((it.get("status")?.asString ?: "") in READY_STATUSES) 0 else 1 }
        for (device in rows) {
            tableModel.addRow(
                arrayOf(
                    device.get("id")?.asString ?: "",
                    device.get("name")?.asString ?: "",
                    device.get("platform")?.asString ?: "",
                    device.get("status")?.asString ?: "",
                ),
            )
        }
    }

    /** A platform glyph so Android vs iOS reads at a glance. */
    private fun platformLabel(platform: String): String = when (platform.lowercase()) {
        "android" -> "🤖 android"
        "ios" -> "🍎 ios"
        else -> platform
    }

    /** Status → colour: ready is green, connected-but-not-ready is amber, else grey. */
    private fun statusColor(status: String): java.awt.Color = when (status.lowercase()) {
        in READY_STATUSES -> MtrColors.ready
        "offline", "unauthorized" -> MtrColors.notReady
        else -> JBColor.GRAY
    }
    
    /**
     * Install a build (.apk / .app) onto the selected device via the daemon's
     * app/install RPC — the IDE side of the install → crawl → cleanup flow.
     */
    private fun installBuild() {
        val row = table.selectedRow
        if (row < 0) {
            Notifier.warn(project, "Install build", "Select a device first.")
            return
        }
        val deviceId = tableModel.getValueAt(row, 0)?.toString().orEmpty()
        val platform = tableModel.getValueAt(row, 2)?.toString().orEmpty().ifEmpty { "android" }

        // IDE file chooser (consistent look, remembers the last dir) — .apk is a file,
        // .app is a bundle directory, so allow either.
        val descriptor = FileChooserDescriptorFactory.createSingleFileOrFolderDescriptor()
            .withTitle("Select a Build (.apk / .app)")
        val appPath = (FileChooser.chooseFile(descriptor, project, null) ?: return).path

        (object : SwingWorker<JsonObject?, Void>() {
            override fun doInBackground(): JsonObject? {
                return try {
                    daemonService.installApp(platform, deviceId, appPath)
                } catch (e: Exception) {
                    JsonObject().apply {
                        addProperty("ok", false)
                        addProperty("detail", Notifier.userMessage(e))
                    }
                }
            }

            override fun done() {
                val result = get()
                val ok = result?.get("ok")?.asBoolean ?: false
                val detail = result?.get("detail")?.asString ?: "No response from the engine."
                if (ok) {
                    Notifier.info(project, "Install build", "Installed on $deviceId.")
                } else {
                    Notifier.error(project, "Install build", "Install failed: $detail")
                }
            }
        }).execute()
    }

    /**
     * Boot an emulator/simulator without leaving the IDE: offer the installed
     * Android AVDs (device/listAvds) and the shut-down iOS simulators (device/list),
     * then device/start the chosen one. Booting is async — the device shows up on a
     * later Refresh, which we kick off optimistically.
     */
    private fun bootDevice() {
        (object : SwingWorker<Pair<List<String>, List<Pair<String, String>>>, Void>() {
            // labels shown to the user, and the parallel (platform, target) to boot.
            override fun doInBackground(): Pair<List<String>, List<Pair<String, String>>> {
                val labels = mutableListOf<String>()
                val targets = mutableListOf<Pair<String, String>>()
                try {
                    daemonService.listAvds()?.getAsJsonArray("avds")?.forEach {
                        val avd = it.asString
                        labels.add("Android AVD — $avd")
                        targets.add("android" to avd)
                    }
                } catch (_: Exception) {}
                try {
                    daemonService.listDevices("ios")?.getAsJsonArray("devices")?.forEach {
                        val d = it.asJsonObject
                        if ((d.get("status")?.asString ?: "") == "shutdown") {
                            val name = d.get("name")?.asString ?: ""
                            val udid = d.get("id")?.asString ?: ""
                            labels.add("iOS Simulator — $name")
                            targets.add("ios" to udid)
                        }
                    }
                } catch (_: Exception) {}
                return labels to targets
            }

            override fun done() {
                val (labels, targets) = get()
                if (labels.isEmpty()) {
                    Notifier.info(
                        project,
                        "Boot device",
                        "No bootable AVDs or shut-down simulators found. Is the engine running?",
                    )
                    return
                }
                // A lightweight list popup (the non-deprecated replacement for the old
                // Messages.showChooseDialog combo). Async: boot the chosen device in the
                // item-chosen callback; dismissing it (Esc / click away) boots nothing.
                JBPopupFactory.getInstance()
                    .createPopupChooserBuilder(labels)
                    .setTitle("Pick a device to boot")
                    .setItemChosenCallback { chosen ->
                        val idx = labels.indexOf(chosen)
                        if (idx >= 0) {
                            val (platform, target) = targets[idx]
                            startBoot(platform, target, labels[idx])
                        }
                    }
                    .createPopup()
                    .showCenteredInCurrentWindow(project)
            }
        }).execute()
    }

    private fun startBoot(platform: String, target: String, label: String) {
        (object : SwingWorker<JsonObject?, Void>() {
            private var error: String? = null

            override fun doInBackground(): JsonObject? =
                try { daemonService.startDevice(platform, target) } catch (e: Exception) { error = Notifier.userMessage(e); null }

            override fun done() {
                val started = get()?.get("started")?.asBoolean ?: false
                if (started) {
                    Notifier.info(
                        project, "Boot device", "Booting $label — it'll appear here once ready (hit Refresh)."
                    )
                    refreshDevices()
                } else {
                    val err = get()?.get("error")?.asString ?: error ?: "no response from the engine"
                    Notifier.error(project, "Boot device", "Couldn't boot $label: $err")
                }
            }
        }).execute()
    }

    /** Shut down the selected running device (device/stop). */
    private fun shutdownDevice() {
        val row = table.selectedRow
        if (row < 0) {
            Notifier.warn(project, "Shut down device", "Select a running device first.")
            return
        }
        val deviceId = tableModel.getValueAt(row, 0)?.toString().orEmpty()
        val platform = tableModel.getValueAt(row, 2)?.toString().orEmpty().ifEmpty { "android" }
        (object : SwingWorker<JsonObject?, Void>() {
            private var error: String? = null

            override fun doInBackground(): JsonObject? =
                try { daemonService.stopDevice(platform, deviceId) } catch (e: Exception) { error = Notifier.userMessage(e); null }

            override fun done() {
                val stopped = get()?.get("stopped")?.asBoolean ?: false
                if (stopped) refreshDevices()
                else Notifier.error(
                    project, "Shut down device", "Couldn't shut down $deviceId: ${get()?.get("error")?.asString ?: error ?: "no response"}"
                )
            }
        }).execute()
    }

    fun getPanel(): JComponent = panel

    /** The device list is a read-only view: an editable cell let a double-click rewrite a
     *  device id, which Install / Shut Down then read back and sent to the engine. */
    internal class ReadOnlyTableModel(columns: Array<String>) : DefaultTableModel(columns, 0) {
        override fun isCellEditable(row: Int, column: Int): Boolean = false
    }

    private companion object {
        /** The statuses the engine reports for a device that can be crawled right now:
         *  "online" for adb (already normalized from adb's raw "device"), "booted" for a
         *  simulator. Same pair GenerateKitAction picks a device by. */
        private val READY_STATUSES = setOf("online", "booted")
    }
}
