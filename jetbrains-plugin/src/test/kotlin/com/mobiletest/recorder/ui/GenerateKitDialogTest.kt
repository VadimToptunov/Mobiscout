package com.mobiletest.recorder.ui

import com.google.gson.JsonObject
import com.mobiletest.recorder.settings.MTRSettings
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File

/**
 * The default output dir ("mobile-tests") is relative; the GUI-launched engine's working
 * directory is not the project, so a relative path lands "nowhere" (U1). These pin the
 * resolution: a relative path is anchored to the project root; anything already absolute,
 * or given no project root, is left alone.
 */
class GenerateKitDialogTest {

    @Test
    fun `a relative output is anchored to the project root`() {
        val resolved = GenerateKitDialog.resolveOutputPath("mobile-tests", "/home/u/proj")
        assertEquals(File("/home/u/proj", "mobile-tests").path, resolved)
        assertEquals(File(resolved).isAbsolute, true)
    }

    @Test
    fun `an absolute output is left unchanged`() {
        val abs = File("/tmp/kits").path
        assertEquals(abs, GenerateKitDialog.resolveOutputPath(abs, "/home/u/proj"))
    }

    @Test
    fun `no project root leaves the path as given`() {
        assertEquals("mobile-tests", GenerateKitDialog.resolveOutputPath("mobile-tests", null))
    }

    // --- gate-passing waypoints ------------------------------------------------------
    //
    // A banking app puts a one-time code behind the password, so a crawl that can only pass
    // the password stops one screen short of the app. Verified against a live app: with both
    // gates the crawler types the credentials, then real time-based codes, and tags what it
    // finds behind them as gated. These pin the shape the engine expects.

    @Test
    fun `no username means no gate to pass`() {
        assertEquals(emptyList<Map<String, Any>>(), GenerateKitDialog.buildGates("", "pw", "Log in", "", ""))
    }

    @Test
    fun `a password gate is one waypoint`() {
        val gates = GenerateKitDialog.buildGates("demo", "pw", "Log in", "", "")
        assertEquals(1, gates.size)
        assertEquals("fill", gates[0]["action"])
        val data = gates[0]["data"] as Map<*, *>
        assertEquals(mapOf("user" to "demo", "password" to "pw"), data["fields"])
        assertEquals("Log in", data["submit"])
    }

    @Test
    fun `a one-time code is a second gate, after the password`() {
        val gates = GenerateKitDialog.buildGates("demo", "pw", "Log in", "JBSWY3DPEHPK3PXP", "Verify")
        assertEquals(listOf("fill", "totp"), gates.map { it["action"] })  // order is the passing order
        val otp = gates[1]["data"] as Map<*, *>
        assertEquals("JBSWY3DPEHPK3PXP", otp["secret"])
        assertEquals("Verify", otp["submit"])
    }

    @Test
    fun `the submit labels fall back to sensible defaults`() {
        val gates = GenerateKitDialog.buildGates("demo", "pw", "", "SECRET", "")
        assertEquals("log in", (gates[0]["data"] as Map<*, *>)["submit"])
        assertEquals("verify", (gates[1]["data"] as Map<*, *>)["submit"])
    }

    @Test
    fun `one suite for Android and iOS refuses a framework that cannot run on both`() {
        // Espresso is Android instrumentation and Maestro flows are per platform: neither can be
        // ONE suite for both, so the dialog must say so before a crawl is spent on it.
        assertEquals(true, GenerateKitDialog.CROSS_PLATFORM_UNSUPPORTED.containsKey("kotlin_espresso"))
        assertEquals(true, GenerateKitDialog.CROSS_PLATFORM_UNSUPPORTED.containsKey("maestro"))
        for (target in listOf("python_pytest", "java_testng", "kotlin_appium", "js_webdriverio", "csharp_nunit")) {
            assertEquals(false, GenerateKitDialog.CROSS_PLATFORM_UNSUPPORTED.containsKey(target), target)
        }
    }

    // --- first impression: the form starts filled in from the open project -----------------

    private fun app(pkg: String, platform: String) = JsonObject().apply {
        addProperty("package", pkg)
        addProperty("platform", platform)
    }

    @Test
    fun `no stored language follows the project - Kotlin for a Gradle Kotlin DSL project`(@TempDir dir: File) {
        File(dir, "build.gradle.kts").writeText("plugins {}")
        assertEquals("kotlin", GenerateKitDialog.dialogLanguage(MTRSettings.Language.AUTO, dir.path))
    }

    @Test
    fun `no stored language and no Gradle Kotlin DSL defaults to Python`(@TempDir dir: File) {
        assertEquals("python", GenerateKitDialog.dialogLanguage(MTRSettings.Language.AUTO, dir.path))
        assertEquals("python", GenerateKitDialog.dialogLanguage(MTRSettings.Language.AUTO, null))
    }

    @Test
    fun `a stored language wins over the project, and every stored value maps to a dialog entry`(@TempDir dir: File) {
        File(dir, "build.gradle.kts").writeText("plugins {}")
        val dialogIds = setOf("python", "java", "javascript", "kotlin", "csharp", "maestro")
        assertEquals("csharp", GenerateKitDialog.dialogLanguage(MTRSettings.Language.CSHARP, dir.path))
        assertEquals("maestro", GenerateKitDialog.dialogLanguage(MTRSettings.Language.MAESTRO, dir.path))
        assertEquals("python", GenerateKitDialog.dialogLanguage(MTRSettings.Language.PYTHON, dir.path))
        assertEquals("javascript", GenerateKitDialog.dialogLanguage(MTRSettings.Language.TYPESCRIPT, dir.path))
        for (language in MTRSettings.Language.entries) {
            val id = GenerateKitDialog.dialogLanguage(language, dir.path)
            assertEquals(true, id in dialogIds, "$language -> $id")
        }
    }

    @Test
    fun `a settings file that never chose a language reads back as AUTO`() {
        // Default values aren't written to the settings file, so this is what an untouched
        // install (and every install that kept the old PYTHON default) loads.
        assertEquals(MTRSettings.Language.AUTO, MTRSettings.State().preferredLanguage)
    }

    @Test
    fun `ids are shown by their display label`() {
        assertEquals("C#", GenerateKitDialog.displayLabel("csharp"))
        assertEquals("iOS", GenerateKitDialog.displayLabel("ios"))
        assertEquals("Android", GenerateKitDialog.displayLabel("android"))
        assertEquals("JavaScript", GenerateKitDialog.displayLabel("javascript"))
        assertEquals("Maestro", GenerateKitDialog.displayLabel("maestro"))
        assertEquals("Appium", GenerateKitDialog.displayLabel("appium"))
        assertEquals("something-new", GenerateKitDialog.displayLabel("something-new"))
        // Every Language the settings page can hold has a label, not a raw constant.
        for (language in listOf("auto", "python", "java", "kotlin", "javascript", "csharp", "maestro")) {
            assertEquals(false, GenerateKitDialog.displayLabel(language) == language, language)
        }
    }

    @Test
    fun `a reloaded device list keeps the device the user picked or typed`() {
        val devices = listOf("emulator-5554" to "android", "SIM-1" to "ios")
        assertEquals("my-typed-serial", GenerateKitDialog.chooseDevice("my-typed-serial", devices, "android"))
        assertEquals("SIM-1", GenerateKitDialog.chooseDevice("SIM-1", devices, "android"))
    }

    @Test
    fun `with nothing picked the first running device of the form's platform is selected`() {
        val devices = listOf("SIM-1" to "ios", "emulator-5554" to "android", "emulator-5556" to "android")
        assertEquals("emulator-5554", GenerateKitDialog.chooseDevice("", devices, "android"))
        assertEquals("SIM-1", GenerateKitDialog.chooseDevice(" ", devices, "ios"))
        // Only a device of the other platform: select none — Generate boots one of the right kind.
        assertEquals("", GenerateKitDialog.chooseDevice("", listOf("SIM-1" to "ios"), "android"))
        assertEquals("", GenerateKitDialog.chooseDevice("", emptyList(), "android"))
    }

    @Test
    fun `several detected apps fill the form from the one on the form's platform`() {
        val apps = listOf(app("com.acme.ios", "ios"), app("com.acme.bank", "android"))
        assertEquals("com.acme.bank", GenerateKitDialog.preferredApp(apps, "android").get("package").asString)
        assertEquals("com.acme.ios", GenerateKitDialog.preferredApp(apps, "ios").get("package").asString)
        assertEquals(
            "com.acme.ios",
            GenerateKitDialog.preferredApp(listOf(app("com.acme.ios", "ios")), "android").get("package").asString,
        )
    }

    @Test
    fun `the detection status says what was found`() {
        assertEquals(
            "No Android or iOS app found in this project — enter the package id",
            GenerateKitDialog.detectSummary(emptyList()),
        )
        assertEquals(
            "Detected com.acme.bank (Android) in this project",
            GenerateKitDialog.detectSummary(listOf(app("com.acme.bank", "android"))),
        )
        assertEquals(
            "2 apps detected in this project: com.acme.bank (Android), com.acme.ios (iOS)",
            GenerateKitDialog.detectSummary(listOf(app("com.acme.bank", "android"), app("com.acme.ios", "ios"))),
        )
    }

    @Test
    fun `the form scrolls instead of growing past the screen`() {
        assertEquals(500, GenerateKitDialog.cappedFormHeight(500, 1080))  // fits: unchanged
        assertEquals(537, GenerateKitDialog.cappedFormHeight(900, 768))  // 13" laptop: capped to 70%
    }
}
