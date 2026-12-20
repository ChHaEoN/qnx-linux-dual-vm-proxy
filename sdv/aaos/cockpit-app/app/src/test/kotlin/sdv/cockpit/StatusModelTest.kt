package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// JVM tests of the Orin status's pure model, PC only (hosted CI builds no Android). Every value is a design value or a
// made-up status; nothing here is a result.
class StatusModelTest {

    private val image = "sha256:" + "ab".repeat(32)

    private fun whole(): Map<String, String?> = mapOf(
        "image_id" to image, "scenario" to "s1-demo", "result" to "applied", "cockpit_link" to "up",
    )

    // --- only the allowlisted keys, every other key dropped unshown -------------------------------------------------

    @Test fun acceptsAWholeStatus() {
        val s = StatusModel.accept(whole())
        assertEquals(OrinStatus(OtaStatus(image, "s1-demo", "applied"), "up"), s)
    }

    @Test fun dropsEveryKeyOffTheAllowlistUnshown() {
        val planted = whole() + mapOf(
            "verdict" to "ACCEPT", "monitor" to "up", "address" to "192.0.2.10", "0x1140050e" to "49",
            "rate_hz" to "10", "cause" to "pull failed",
        )
        val s = StatusModel.accept(planted)
        assertEquals(StatusModel.accept(whole()), s)
        val shown = StatusModel.screen(s, 3, 3)
        val texts = listOf(shown.imageId, shown.scenario, shown.result, shown.link)
        for (v in listOf("ACCEPT", "192.0.2.10", "49", "10", "pull failed")) {
            assertFalse(v, texts.any { it.contains(v) })
        }
        assertEquals(StatusChannel.KEYS.toSet(), StatusModel.encode(s!!).keys)
    }

    @Test fun anOffAllowlistKeyAloneIsNothingToShow() {
        assertNull(StatusModel.accept(mapOf("verdict" to "ACCEPT")))
        assertNull(StatusModel.accept(emptyMap()))
    }

    @Test fun refusesAValueOffItsRule() {
        val bad = listOf(
            "image_id" to "sha256:" + "AB".repeat(32), "image_id" to "sha256:" + "ab".repeat(31),
            "image_id" to "$image;reboot", "image_id" to "", "scenario" to "s1 demo", "scenario" to "-s1",
            "scenario" to "s".repeat(49), "scenario" to "", "result" to "ok", "result" to null, "result" to "APPLIED",
            "cockpit_link" to "sideways", "cockpit_link" to null, "cockpit_link" to "UP",
        )
        for ((k, v) in bad) {
            assertNull("$k=$v", StatusModel.accept(whole() + mapOf(k to v)))
        }
    }

    @Test fun refusesAnOtaPartWithoutAllThreeKeys() {
        for (k in listOf("image_id", "scenario", "result")) {
            assertNull(k, StatusModel.accept(whole() - k))
        }
    }

    @Test fun aNullImageOrScenarioShowsNone() {
        val s = StatusModel.accept(mapOf("image_id" to null, "scenario" to null, "result" to "refused"))
        assertEquals(OrinStatus(OtaStatus(null, null, "refused"), null), s)
        val shown = StatusModel.screen(s, 1, 1)
        assertEquals(StatusModel.NONE, shown.imageId)
        assertEquals(StatusModel.NONE, shown.scenario)
        assertEquals("refused", shown.result)
        assertEquals(CockpitModel.NO_DATA, shown.link)
    }

    @Test fun eitherPartAloneIsAWholeStatusOfThatPart() {
        val link = StatusModel.accept(mapOf("cockpit_link" to "down"))
        assertEquals(OrinStatus(null, "down"), link)
        val shown = StatusModel.screen(link, 1, 1)
        assertEquals(CockpitModel.NO_DATA, shown.imageId)
        assertEquals(CockpitModel.NO_DATA, shown.scenario)
        assertEquals(CockpitModel.NO_DATA, shown.result)
        assertEquals("down", shown.link)
        val ota = StatusModel.accept(whole() - "cockpit_link")
        assertEquals(OrinStatus(OtaStatus(image, "s1-demo", "applied"), null), ota)
    }

    @Test fun eachResultAndLinkIsShownAsSent() {
        for (r in StatusChannel.RESULTS) {
            assertEquals(r, StatusModel.screen(StatusModel.accept(whole() + mapOf("result" to r)), 1, 1).result)
        }
        for (l in StatusChannel.LINKS) {
            assertEquals(l, StatusModel.screen(StatusModel.accept(whole() + mapOf("cockpit_link" to l)), 1, 1).link)
        }
    }

    // --- the age in sessions, never a figure -------------------------------------------------------------------------

    @Test fun eachAgeOfTheStatus() {
        val s = StatusModel.accept(whole())
        assertEquals(StatusAge.THIS_SESSION, StatusModel.screen(s, 4, 4).age)
        assertEquals(StatusAge.EARLIER_SESSION, StatusModel.screen(s, 3, 4).age)
        assertEquals(StatusAge.EARLIER_SESSION, StatusModel.screen(s, 5, 4).age)
        assertEquals(StatusAge.UNKNOWN, StatusModel.screen(s, null, 4).age)
        assertEquals(StatusAge.UNKNOWN, StatusModel.screen(s, 4, null).age)
        assertEquals(StatusAge.NONE, StatusModel.screen(null, 4, 4).age)
        assertEquals(StatusAge.NONE, StatusModel.screen(null, null, null).age)
    }

    @Test fun noStatusShowsNoDataEverywhere() {
        val shown = StatusModel.screen(null, 2, 2)
        for (t in listOf(shown.imageId, shown.scenario, shown.result, shown.link)) {
            assertEquals(CockpitModel.NO_DATA, t)
        }
    }

    @Test fun theScreenHoldsTheFourValuesAndTheAgeOnly() {
        val names = StatusScreen::class.java.declaredFields.map { it.name }.filter { !it.startsWith("$") }.sorted()
        assertEquals(listOf("age", "imageId", "link", "result", "scenario"), names)
    }

    // --- the screen's forms: the image id shortened to fit, the null outside both token forms ----------------------

    @Test fun theImageIdIsShownByItsFirstTwelveHexDigits() {
        val id = "sha256:" + "0123456789abcdef".repeat(4)
        val s = StatusModel.accept(whole() + mapOf("image_id" to id))
        assertEquals(OtaStatus(id, "s1-demo", "applied"), s!!.ota)
        assertEquals("sha256:0123456789ab...", StatusModel.screen(s, 1, 1).imageId)
        assertEquals(s, StatusModel.decode(StatusModel.encode(s)))
    }

    @Test fun theNullsTextIsNoValueOfEitherForm() {
        assertFalse(StatusChannel.SCENARIO_RE.matches(StatusModel.NONE))
        assertFalse(StatusChannel.IMAGE_ID_RE.matches(StatusModel.NONE))
        assertFalse(StatusModel.NONE == CockpitModel.NO_DATA)
        val named = StatusModel.screen(StatusModel.accept(whole() + mapOf("scenario" to "none")), 1, 1)
        val nulled = StatusModel.screen(StatusModel.accept(whole() + mapOf("scenario" to null)), 1, 1)
        assertFalse(named.scenario == nulled.scenario)
    }

    // --- the store's form: judged again on load ----------------------------------------------------------------------

    @Test fun aStoredStatusIsJudgedAgainOnLoad() {
        for (m in listOf(whole(), mapOf("image_id" to null, "scenario" to null, "result" to "refused"),
                         mapOf("cockpit_link" to "down"))) {
            val s = StatusModel.accept(m)
            assertNotNull(s)
            assertEquals(s, StatusModel.decode(StatusModel.encode(s!!)))
        }
        val stored = StatusModel.encode(StatusModel.accept(whole())!!)
        assertNull(StatusModel.decode(stored + mapOf("result" to "vok")))
        assertNull(StatusModel.decode(stored + mapOf("result" to "applied")))
        assertNull(StatusModel.decode(stored + mapOf("result" to 7)))
        assertNull(StatusModel.decode(stored + mapOf("cockpit_link" to 1)))   // a stored link of no string: no status
        assertNull(StatusModel.decode(mapOf("cockpit_link" to 1)))
        assertNull(StatusModel.decode(emptyMap<String, Any?>()))
        assertEquals(StatusModel.decode(stored), StatusModel.decode(stored + mapOf("verdict" to "vACCEPT")))
    }

    @Test fun aNullIsStoredApartFromAValue() {
        val extras = mapOf("image_id" to null, "scenario" to "n", "result" to "applied")
        val stored = StatusModel.encode(StatusModel.accept(extras)!!)
        assertEquals(OtaStatus(null, "n", "applied"), StatusModel.decode(stored)!!.ota)
        assertTrue(stored.values.all { it == "n" || it.startsWith("v") })
    }
}
