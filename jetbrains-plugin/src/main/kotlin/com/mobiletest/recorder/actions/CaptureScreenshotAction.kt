package com.mobiletest.recorder.actions

import com.intellij.openapi.actionSystem.ActionUpdateThread
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.fileChooser.FileChooserFactory
import com.intellij.openapi.fileChooser.FileSaverDescriptor
import com.intellij.openapi.progress.ProgressIndicator
import com.intellij.openapi.progress.ProgressManager
import com.intellij.openapi.progress.Task
import com.intellij.openapi.project.Project
import com.intellij.openapi.vfs.VirtualFile
import com.mobiletest.recorder.services.MTRDaemonService
import com.mobiletest.recorder.services.MTRToolWindowService
import java.util.Base64
import com.mobiletest.recorder.ui.Notifier

class CaptureScreenshotAction : AnAction() {
    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val daemonService = ApplicationManager.getApplication().getService(MTRDaemonService::class.java)
        
        // Use the session started from the Screen panel; without one there's no
        // device to screenshot, so tell the user how to get one.
        val sessionId = project.getService(MTRToolWindowService::class.java).screenPanel?.activeSessionId()
        if (sessionId == null) {
            Notifier.info(
                project,
                "No Session",
                "No active device session. Open the Mobiscout tool window → Screen tab → Start Session first.",
            )
            return
        }

        // The screenshot RPC blocks (an Appium capture takes seconds; the client's timeout
        // backstop is 600 s) — run it off the EDT, then save + notify back on the EDT.
        ProgressManager.getInstance().run(object : Task.Backgroundable(project, "Capturing screenshot", false) {
            override fun run(indicator: ProgressIndicator) {
                indicator.isIndeterminate = true
                val imageBytes = try {
                    val result = daemonService.getScreenshot(sessionId, "png")
                    val base64Data = result?.get("data")?.asString
                    if (base64Data == null) {
                        // Don't fail silently — say the engine returned no image.
                        ApplicationManager.getApplication().invokeLater {
                            Notifier.warn(project, "Screenshot", "The engine returned no screenshot data.")
                        }
                        return
                    }
                    Base64.getDecoder().decode(base64Data)
                } catch (ex: Exception) {
                    ApplicationManager.getApplication().invokeLater {
                        Notifier.error(
                            project,
                            "Screenshot",
                            "Couldn't capture the screen: ${Notifier.userMessage(ex)}",
                            Notifier.showEngineLogAction(project),
                        )
                    }
                    return
                }
                ApplicationManager.getApplication().invokeLater { saveScreenshot(project, imageBytes) }
            }
        })
    }

    /** Prompt for a location and write the PNG — on the EDT (the file-save dialog needs it). */
    private fun saveScreenshot(project: Project, imageBytes: ByteArray) {
        // The (title, description, vararg extensions) constructor is @Deprecated (not
        // for-removal) from 252 on. Its non-deprecated replacements — the (String, String)
        // and single-String (String, String, String) constructors — don't exist at our
        // sinceBuild floor (243 / 2024.3); a (title, description) call there still binds to
        // this vararg ctor. So it stays until the floor rises above 243. The verifier reports
        // it as "1 usage of deprecated API" and remains Compatible.
        val descriptor = FileSaverDescriptor("Save Screenshot", "Save device screenshot", "png")
        val saveDialog = FileChooserFactory.getInstance().createSaveFileDialog(descriptor, project)
        // Cast the null baseDir to disambiguate the VirtualFile? vs Path? save() overloads.
        val fileWrapper = saveDialog.save(null as VirtualFile?, "screenshot.png") ?: return
        val file = fileWrapper.file
        file.writeBytes(imageBytes)
        Notifier.info(project, "Success", "Screenshot saved to ${file.absolutePath}")
    }

    override fun getActionUpdateThread() = ActionUpdateThread.BGT

    override fun update(e: AnActionEvent) {
        val daemonService = ApplicationManager.getApplication().getService(MTRDaemonService::class.java)
        e.presentation.isEnabled = daemonService.isRunning()
    }
}
