package com.mobiletest.recorder

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.w3c.dom.Element
import java.io.File
import java.util.ResourceBundle
import javax.xml.parsers.DocumentBuilderFactory

/**
 * Pins what a user sees of the plugin before running it: the Marketplace listing and the names
 * in the Tools menu and the notification settings. The ids stay stable (keymaps and
 * per-group notification settings key on them); only the shown text changes.
 */
class PluginXmlTest {

    private val doc = javaClass.getResourceAsStream("/META-INF/plugin.xml").use {
        DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(it)
    }

    private fun elements(tag: String): List<Element> =
        doc.getElementsByTagName(tag).let { nodes -> (0 until nodes.length).map { nodes.item(it) as Element } }

    private fun text(tag: String): String = elements(tag).single().textContent

    @Test
    fun `the notification group keeps its id and is shown as Mobiscout`() {
        val group = elements("notificationGroup").single()
        assertEquals("Mobiscout Framework", group.getAttribute("id"))
        val bundle = ResourceBundle.getBundle(group.getAttribute("bundle"))
        assertEquals("Mobiscout", bundle.getString(group.getAttribute("key")))
    }

    @Test
    fun `the Tools menu group is called Mobiscout`() {
        val group = elements("group").single { it.getAttribute("id") == "MTR.MobiscoutActions" }
        assertEquals("Mobiscout", group.getAttribute("text"))
    }

    @Test
    fun `Generate reads as a run action, not a download`() {
        val action = elements("action").single { it.getAttribute("id") == "MTR.GenerateKit" }
        assertEquals("Generate Test Kit…", action.getAttribute("text"))
        assertEquals("AllIcons.Actions.Execute", action.getAttribute("icon"))
    }

    @Test
    fun `the listing leads with the output and makes no promise the plugin does not keep`() {
        val description = text("description")
        val firstParagraph = description.substringAfter("<p>").substringBefore("</p>")
        assertTrue(firstParagraph.contains("runnable"), firstParagraph)
        assertTrue(firstParagraph.contains("nothing uploaded"), firstParagraph)
        // The dialog never sends only_new/diff, so "only what's new" was a false promise.
        assertFalse(description.contains("what's new", ignoreCase = true))
        // The engine download is disclosed, with its verification.
        assertTrue(description.contains("SHA-256"))
        assertTrue(description.contains("Requirements"))
    }

    @Test
    fun `the listing, change-notes and README name no action the plugin does not have`() {
        // The plugin registers no security scan, no APK/IPA scan and no selector-healing action,
        // and it downloads its own engine — so none of these may be promised or asked for.
        val texts = listOf(
            "description" to text("description"),
            "change-notes" to text("change-notes"),
            "README" to File("README.md").readText(),  // Gradle runs tests from jetbrains-plugin/
        )
        for ((name, body) in texts) {
            for (claim in listOf("Security Scan", "security scan", "APK/IPA", "Heal Selector", "pip install")) {
                assertFalse(body.contains(claim), "$name promises \"$claim\"")
            }
        }
    }

    @Test
    fun `the README asks for no input the Generate dialog does not have`() {
        // GenerateKitDialog has no source-code field and params() sends no source path.
        val readme = File("README.md").readText()
        for (claim in listOf("its source", "source code")) {
            assertFalse(readme.contains(claim, ignoreCase = true), "README asks for \"$claim\"")
        }
    }

    @Test
    fun `the README does not say the dialog remembers your picks`() {
        // GenerateKitDialog only reads its platform/language defaults from MTRSettings; nothing writes
        // the dialog's picks back, so only the Settings page changes them.
        val readme = File("README.md").readText()
        assertFalse(Regex("you pick[^.]*remembered").containsMatchIn(readme), "README says dialog picks are remembered")
        assertTrue(readme.contains("Settings ▸ Mobiscout"), "README does not say where the dialog defaults come from")
    }

    @Test
    fun `the listing and change-notes carry no emoji`() {
        for (tag in listOf("description", "change-notes")) {
            val emoji = text(tag).codePoints().filter { it >= 0x1F000 }.toArray()
            assertEquals(0, emoji.size, "$tag has emoji")
        }
    }
}
