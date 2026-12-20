package com.mobiletest.recorder.ui

import com.intellij.notification.Notification
import com.intellij.notification.NotificationAction
import com.intellij.notification.NotificationGroupManager
import com.intellij.notification.NotificationType
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.fileEditor.OpenFileDescriptor
import com.intellij.openapi.options.ShowSettingsUtil
import com.intellij.openapi.project.Project
import com.intellij.openapi.util.text.StringUtil
import com.intellij.openapi.vfs.LocalFileSystem
import com.mobiletest.recorder.services.EngineLog
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.settings.MTRSettingsConfigurable
import java.io.File

/**
 * One place for the plugin's balloon notifications.
 *
 * Non-blocking replacements for the old modal `Messages.show*` dialogs: an error,
 * warning or status message that needs no answer belongs in the notification balloon,
 * not a popup the user must click through. (Genuine questions — pick one of N, confirm
 * a destructive action — still use a dialog.)
 */
object Notifier {
    // The group's id — kept stable so users' per-group notification settings survive. Its
    // display name ("Mobiscout") comes from the bundle key in plugin.xml.
    private const val GROUP = "Mobiscout Framework"

    fun info(project: Project?, title: String, message: String, vararg actions: AnAction) =
        show(project, title, message, NotificationType.INFORMATION, actions)

    fun warn(project: Project?, title: String, message: String, vararg actions: AnAction) =
        show(project, title, message, NotificationType.WARNING, actions)

    fun error(project: Project?, title: String, message: String, vararg actions: AnAction) =
        show(project, title, message, NotificationType.ERROR, actions)

    private fun show(project: Project?, title: String, message: String, type: NotificationType, actions: Array<out AnAction>) {
        // Notification text is HTML, and much of it is engine-supplied (an Appium error, a
        // path, a device name): escape it so a "<" in it can't swallow the rest of the message.
        val notification = NotificationGroupManager.getInstance()
            .getNotificationGroup(GROUP)
            .createNotification(StringUtil.escapeXmlEntities(title), StringUtil.escapeXmlEntities(message), type)
        actions.forEach { notification.addAction(it) }
        notification.notify(project)
    }

    private val RPC_PREFIX = Regex("""JSON-RPC Error \(-?\d+\):\s*""")
    // The plugin's OWN transport strings (JsonRpcClient), matched exactly. Engine and
    // third-party text — adb's "cannot connect to daemon", an engine "within 500ms" — is
    // the real cause in its own words and must reach the user untouched.
    private val RPC_TIMEOUT = Regex("""No response from daemon for '([^']*)' within (\d+)ms""")
    private val CONNECTION_CLOSED = Regex("""^daemon connection closed$|^Daemon connection is closed; cannot call '[^']*'\.$""")

    /**
     * The words to show the user for a failure: the cause in plain language, not transport
     * noise. Strips the `JSON-RPC Error (n):` prefix (anywhere — an install failure wraps the
     * engine's error in its own message), and rewrites only the plugin's own transport
     * messages: an RPC timeout says "engine" (the user never installed a daemon) and a
     * duration they can read, and a dead connection is named for what it is — the engine
     * stopped. Everything else is passed through as the engine or tool wrote it.
     */
    fun userMessage(error: Throwable): String {
        val raw = error.message?.trim().orEmpty()
        if (raw.isEmpty()) return "Unexpected error (${error.javaClass.simpleName})."
        return userMessage(raw)
    }

    /** [userMessage] for an error that arrives as text (a JSON-RPC error object's message). */
    fun userMessage(message: String): String {
        val text = message.trim().replace(RPC_PREFIX, "")
        if (CONNECTION_CLOSED.containsMatchIn(text)) {
            return "The Mobiscout engine stopped while working on this. Restart it and try again."
        }
        return text.replace(RPC_TIMEOUT) {
            "No response from the engine for '${it.groupValues[1]}' within ${humanDuration(it.groupValues[2].toLong())}"
        }
    }

    /** Why the engine didn't start, for "Couldn't start the engine". An engine that exits while
     *  starting (a crash at start-up — the most common start failure after the download) closes
     *  the connection mid health/check: say that, and where its cause is, not "connection closed". */
    fun engineStartFailure(error: Throwable): String {
        val text = error.message?.trim().orEmpty().replace(RPC_PREFIX, "")
        if (CONNECTION_CLOSED.containsMatchIn(text)) return "The engine exited while starting — see the engine log."
        return userMessage(error)
    }

    /** 1_800_000 → "30 minutes", 15_000 → "15 seconds". */
    internal fun humanDuration(ms: Long): String {
        if (ms >= 60_000) {
            val minutes = (ms + 30_000) / 60_000
            return if (minutes == 1L) "1 minute" else "$minutes minutes"
        }
        val seconds = maxOf(1L, (ms + 500) / 1_000)
        return if (seconds == 1L) "1 second" else "$seconds seconds"
    }

    // --- actions offered on a notification -------------------------------------------------

    /** Opens the engine's own log (its stderr) in an editor tab — where the real cause of an
     *  engine failure is. The device Logs tab only shows the app's logcat, not this. */
    fun showEngineLogAction(project: Project?): AnAction {
        // The engine this notification is about: a Restart or Retry since starts a new one, and
        // its log is then the previous one (see EngineLog).
        val generation = EngineLog.generation
        return object : NotificationAction("Show engine log") {
            override fun actionPerformed(e: AnActionEvent, notification: Notification) {
                val target = e.project ?: project ?: return
                val log = EngineLog.forGeneration(MTRDaemonService.logDir(), generation)
                if (!openInEditor(target, log)) {
                    info(target, "Engine log", "The engine hasn't written a log yet (${log.path}).")
                }
            }
        }
    }

    /** Runs [retry] once; the notification expires so a second click can't start a second run. */
    fun retryAction(retry: () -> Unit): AnAction = NotificationAction.createSimpleExpiring("Retry", retry)

    /** Opens Settings → Tools → Mobiscout (the preferred emulator/simulator to boot). */
    fun openSettingsAction(project: Project): AnAction =
        NotificationAction.createSimple("Open settings") {
            ShowSettingsUtil.getInstance().showSettingsDialog(project, MTRSettingsConfigurable::class.java)
        }

    /** Open [file] in an editor tab (refreshing the VFS first — it was written outside the
     *  IDE). False when it doesn't exist. */
    fun openInEditor(project: Project, file: File, focus: Boolean = true): Boolean {
        val vf = LocalFileSystem.getInstance().refreshAndFindFileByIoFile(file) ?: return false
        if (vf.isDirectory) return false
        OpenFileDescriptor(project, vf).navigate(focus)
        return true
    }
}
