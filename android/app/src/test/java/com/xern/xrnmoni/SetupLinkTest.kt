package com.xern.xrnmoni

import com.xern.xrnmoni.data.SetupLink
import com.xern.xrnmoni.data.setupLink
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SetupLinkTest {
    private val token = "xrnmoni_0a1b2c3d_" + "aZ9-_".repeat(8) + "abc"

    @Test fun theGetPagesLinkFillsInTheHubAndTheToken() {
        // As web/setup.js's appLink writes it, once the browser has turned intent:// into xrnmoni://.
        val link = "xrnmoni://setup?hub=https%3A%2F%2Fhub.example.org%2Fxrnmoni&token=$token"
        assertEquals(SetupLink("https://hub.example.org/xrnmoni", token), setupLink(link, local = false))
    }

    @Test fun anythingElseFillsInNothing() {
        val hub = "hub=https%3A%2F%2Fhub.example.org%2Fxrnmoni"
        for (link in listOf(
            null, "", "xrnmoni://setup", "xrnmoni://setup?$hub", "xrnmoni://setup?$hub&token=short", "xrnmoni://other?$hub&token=$token",
            "https://setup?$hub&token=$token", "xrnmoni://setup?hub=http%3A%2F%2Fevil.example&token=$token", "xrnmoni://setup?hub=%zz&token=$token",
        )) assertNull(link, setupLink(link, local = false))
    }
}
