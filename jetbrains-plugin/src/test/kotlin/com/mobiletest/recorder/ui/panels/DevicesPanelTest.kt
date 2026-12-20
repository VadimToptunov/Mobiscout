package com.mobiletest.recorder.ui.panels

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

/**
 * The Devices table is a read-only view. Install and Shut Down read the device id back out of
 * the table, so an editable cell let a double-click send a mistyped id to the engine.
 */
class DevicesPanelTest {

    @Test
    fun `no device cell can be edited`() {
        val model = DevicesPanel.ReadOnlyTableModel(arrayOf("ID", "Name", "Platform", "Status"))
        model.addRow(arrayOf("emulator-5554", "Pixel 8", "android", "online"))
        for (column in 0 until model.columnCount) {
            assertEquals(false, model.isCellEditable(0, column), "column $column")
        }
    }
}
