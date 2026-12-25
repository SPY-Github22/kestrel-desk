package com.minialexa

import com.minialexa.link.PairInvitation
import com.minialexa.link.linkFrame
import com.minialexa.link.linkOpId
import com.minialexa.link.readFrame
import com.minialexa.link.validLinkId
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class KestrelLinkTest {
    private val invitation = "kestrel://pair?host=2001%3Adb8%3A%3A1&port=8765&cert_fp=" +
        "a".repeat(64) + "&pair_token=" + "b".repeat(22)

    @Test fun invitationUsesShortLivedTokenAndRejectsUnknownOrRepeatedFields() {
        assertEquals("2001:db8::1", PairInvitation.parse(invitation).host)
        assertEquals(8765, PairInvitation.parse(invitation).port)
        assertThrows(IllegalArgumentException::class.java) { PairInvitation.parse("$invitation&host=other") }
        assertThrows(IllegalArgumentException::class.java) { PairInvitation.parse(invitation.replace("pair_token=", "pin=")) }
        assertThrows(IllegalArgumentException::class.java) { PairInvitation.parse(invitation.replace("port=8765", "port=65535")) }
    }

    @Test fun pathRetriesCarryDifferentFrameIdsAndTheSameOperationId() {
        val operation = linkOpId()
        val payload = JSONObject().put("ok", true)
        val first = readFrame(linkFrame("reply", operation, payload))
        val retry = readFrame(linkFrame("reply", operation, payload))
        assertEquals(operation, first.getString("op_id"))
        assertEquals(operation, retry.getString("op_id"))
        assertTrue(validLinkId(first.getString("id")))
        assertFalse(first.getString("id") == retry.getString("id"))
    }

    @Test fun staleAndUnknownFieldsAreRejected() {
        val operation = linkOpId()
        val frame = JSONObject(linkFrame("reply", operation, JSONObject()))
        assertThrows(IllegalArgumentException::class.java) { readFrame(frame.put("ts", 0).toString()) }
        assertThrows(IllegalArgumentException::class.java) {
            readFrame(linkFrame("reply", operation, JSONObject()).dropLast(1) + ",\"sender_id\":\"spoofed\"}")
        }
    }
}
