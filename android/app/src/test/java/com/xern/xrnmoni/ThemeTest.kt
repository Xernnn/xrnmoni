package com.xern.xrnmoni

import com.xern.xrnmoni.ui.MiSans
import com.xern.xrnmoni.ui.typography
import org.junit.Assert.assertEquals
import org.junit.Test

class ThemeTest {
    /**
     * Material's parts take styles the app didn't set: a text field's label, once it floats above
     * what was typed, is bodySmall, and drew "Hub" and "Token" in Roboto.
     */
    @Test
    fun everyTextStyleIsMiSans() {
        val t = typography
        val styles = mapOf(
            "displayLarge" to t.displayLarge, "displayMedium" to t.displayMedium, "displaySmall" to t.displaySmall,
            "headlineLarge" to t.headlineLarge, "headlineMedium" to t.headlineMedium, "headlineSmall" to t.headlineSmall,
            "titleLarge" to t.titleLarge, "titleMedium" to t.titleMedium, "titleSmall" to t.titleSmall,
            "bodyLarge" to t.bodyLarge, "bodyMedium" to t.bodyMedium, "bodySmall" to t.bodySmall,
            "labelLarge" to t.labelLarge, "labelMedium" to t.labelMedium, "labelSmall" to t.labelSmall,
        )
        for ((name, style) in styles) assertEquals(name, MiSans, style.fontFamily)
    }
}
