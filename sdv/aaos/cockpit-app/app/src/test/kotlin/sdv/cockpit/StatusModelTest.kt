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
        val shown = StatusModel.screen(s, 3, 3, Heard.RECEIVING)
        val texts = listOf(shown.imageId, shown.scenario, shown.result, shown.link)
        for (v in listOf("ACCEPT", "192.0.2.10", "49", "10", "pull failed")) {
            assertFalse(v, texts.any { it.contains(v) })
        }
        assertEquals((StatusChannel.OTA_KEYS + StatusChannel.COCKPIT_LINK).toSet(), StatusModel.encode(s!!).keys)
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
        val shown = StatusModel.screen(s, 1, 1, Heard.RECEIVING)
        assertEquals(StatusModel.NONE, shown.imageId)
        assertEquals(StatusModel.NONE, shown.scenario)
        assertEquals("refused", shown.result)
        assertEquals(CockpitModel.NO_DATA, shown.link)
    }

    @Test fun eitherPartAloneIsAWholeStatusOfThatPart() {
        val link = StatusModel.accept(mapOf("cockpit_link" to "down"))
        assertEquals(OrinStatus(null, "down"), link)
        val shown = StatusModel.screen(link, 1, 1, Heard.RECEIVING)
        assertEquals(CockpitModel.NO_DATA, shown.imageId)
        assertEquals(CockpitModel.NO_DATA, shown.scenario)
        assertEquals(CockpitModel.NO_DATA, shown.result)
        assertEquals("down", shown.link)
        val ota = StatusModel.accept(whole() - "cockpit_link")
        assertEquals(OrinStatus(OtaStatus(image, "s1-demo", "applied"), null), ota)
    }

    @Test fun eachResultAndLinkIsShownAsSent() {
        for (r in StatusChannel.RESULTS) {
            assertEquals(r, StatusModel.screen(StatusModel.accept(whole() + mapOf("result" to r)), 1, 1, Heard.RECEIVING).result)
        }
        for (l in StatusChannel.LINKS) {
            assertEquals(l, StatusModel.screen(StatusModel.accept(whole() + mapOf("cockpit_link" to l)), 1, 1, Heard.RECEIVING).link)
        }
    }

    @Test fun theLinkIsShownOnlyWhileTheOrinIsHeard() {
        val s = StatusModel.accept(whole())
        for (heard in listOf(Heard.SILENT, Heard.NEVER)) {
            val shown = StatusModel.screen(s, 1, 1, heard)
            assertEquals(CockpitModel.NO_DATA, shown.link)
            assertEquals("applied", shown.result)
        }
    }

    // --- the age in sessions, never a figure -------------------------------------------------------------------------

    @Test fun eachAgeOfTheStatus() {
        val s = StatusModel.accept(whole())
        assertEquals(StatusAge.THIS_SESSION, StatusModel.screen(s, 4, 4, Heard.RECEIVING).age)
        assertEquals(StatusAge.EARLIER_SESSION, StatusModel.screen(s, 3, 4, Heard.RECEIVING).age)
        assertEquals(StatusAge.EARLIER_SESSION, StatusModel.screen(s, 5, 4, Heard.RECEIVING).age)
        assertEquals(StatusAge.UNKNOWN, StatusModel.screen(s, null, 4, Heard.RECEIVING).age)
        assertEquals(StatusAge.UNKNOWN, StatusModel.screen(s, 4, null, Heard.RECEIVING).age)
        assertEquals(StatusAge.NONE, StatusModel.screen(null, 4, 4, Heard.RECEIVING).age)
        assertEquals(StatusAge.NONE, StatusModel.screen(null, null, null, Heard.RECEIVING).age)
    }

    @Test fun noStatusShowsNoDataEverywhere() {
        val shown = StatusModel.screen(null, 2, 2, Heard.RECEIVING)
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
        assertEquals("sha256:0123456789ab...", StatusModel.screen(s, 1, 1, Heard.RECEIVING).imageId)
        assertEquals(s, StatusModel.decode(StatusModel.encode(s)))
    }

    @Test fun theNullsTextIsNoValueOfEitherForm() {
        assertFalse(StatusChannel.SCENARIO_RE.matches(StatusModel.NONE))
        assertFalse(StatusChannel.IMAGE_ID_RE.matches(StatusModel.NONE))
        assertFalse(StatusModel.NONE == CockpitModel.NO_DATA)
        val named = StatusModel.screen(StatusModel.accept(whole() + mapOf("scenario" to "none")), 1, 1, Heard.RECEIVING)
        val nulled = StatusModel.screen(StatusModel.accept(whole() + mapOf("scenario" to null)), 1, 1, Heard.RECEIVING)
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

    private fun app(name: String?, state: String?) = StatusModel.accept(mapOf("app_name" to name, "app_state" to state))

    @Test fun theAppPartIsTakenWholeAloneOrBesideTheOthers() {
        for (state in listOf("running", "missing", "missing-until-parked", "not-known")) {
            assertEquals(OrinStatus(null, null, AppStatus("hard-brake-hazard", state)), app("hard-brake-hazard", state))
        }
        assertEquals(OrinStatus(null, "up", AppStatus("a1", "missing")),
            StatusModel.accept(mapOf("cockpit_link" to "up", "app_name" to "a1", "app_state" to "missing")))
        for (bad in listOf(null to "missing", "a" to null, "a" to "gone", "a" to "", "" to "missing", "A" to "missing", "1a" to "missing",
            "a-" to "missing", "a--b" to "missing", "a-1" to "missing", "a b" to "missing", "a\n" to "missing", "a".repeat(33) to "missing")) {
            assertNull("$bad", app(bad.first, bad.second))
        }
        assertEquals(AppStatus(null, "not-known"), app(null, "not-known")?.app)
        assertNull(app(null, "running"))
        assertNull(StatusModel.accept(mapOf("app_state" to "not-known")))
        assertEquals("a".repeat(32), app("a".repeat(32), "missing")?.app?.name)
        assertNull(StatusModel.accept(mapOf("app_name" to "a", "cockpit_link" to "up")))
        assertNull(StatusModel.accept(mapOf("app_state" to "missing", "cockpit_link" to "up")))
    }

    @Test fun anAppOnceNamedStaysNamedAndWithNoWordItsStateIsNotKnown() {
        val missing = OrinStatus(null, "up", AppStatus("a", "missing"))
        val quiet = StatusModel.after(missing, OrinStatus(null, "down"))
        assertEquals(OrinStatus(null, "down", AppStatus("a", "not-known")), quiet)
        val nameless = OrinStatus(null, null, AppStatus(null, "not-known"))
        assertEquals(OrinStatus(null, null, AppStatus("a", "not-known")), StatusModel.after(missing, nameless))
        assertEquals(OrinStatus(null, null), StatusModel.after(null, nameless))
        assertEquals(quiet, StatusModel.decode(StatusModel.encode(quiet)))
        val runs = OrinStatus(null, null, AppStatus("a", "running"))
        assertEquals(runs, StatusModel.after(quiet, runs))
        assertEquals(OrinStatus(null, "up"), StatusModel.after(null, OrinStatus(null, "up")))
    }

    @Test fun theMainScreenNamesAnAppThatIsNotKnownToRun() {
        val runs = AppStatus("a", "running")
        assertNull(StatusModel.appNotice(null, Heard.SILENT))
        assertNull(StatusModel.appNotice(runs, Heard.RECEIVING))
        for (state in listOf("missing", "missing-until-parked", "not-known")) {
            assertEquals(AppStatus("a", state), StatusModel.appNotice(AppStatus("a", state), Heard.RECEIVING))
        }
        for (heard in listOf(Heard.SILENT, Heard.NEVER)) for (state in listOf("running", "missing", "missing-until-parked")) {
            assertEquals(AppStatus("a", "not-known"), StatusModel.appNotice(AppStatus("a", state), heard))
        }
    }

    @Test fun anAppsNameIsShownInWords() {
        assertEquals("Hazard warning at hard braking", StatusModel.appWords("hard-brake-hazard"))
        assertEquals("Speed warning", StatusModel.appWords("overspeed-warning"))
        assertEquals("Some new app", StatusModel.appWords("some-new-app"))
    }

    // --- the last refused wish: only information ---------------------------------------------------------------------

    private val refused = mapOf("wish_key" to "0x11400600", "wish_reason" to "not_standing")

    @Test fun aRefusedWishIsTakenAndOneOffItsRuleRefusesNothing() {
        for (key in CockpitTable.ENTRIES.filter { it.settable }.map { it.key }) for (reason in StatusChannel.WISH_REASONS) {
            val s = StatusModel.accept(whole() + mapOf("wish_key" to key, "wish_reason" to reason))
            assertEquals(WishRefusal(key, reason), s?.wish)
            assertEquals(s, StatusModel.decode(StatusModel.encode(s!!)))
        }
        val bad = listOf("wish_key" to "0x11400605", "wish_key" to "Distance", "wish_key" to null, "wish_reason" to "applied",
            "wish_reason" to "free text", "wish_reason" to null)
        for (b in bad) assertEquals("$b", StatusModel.accept(whole()), StatusModel.accept(whole() + refused + b))
        for (k in refused.keys) {
            assertEquals(StatusModel.accept(whole()), StatusModel.accept(whole() + refused - k))
            assertNull(StatusModel.accept(refused - k))
        }
    }

    @Test fun aStatusWithoutTheRefusalTakesItAway() {
        val with = StatusModel.accept(whole() + refused)!!
        assertEquals(with, StatusModel.after(null, with))
        assertNull(StatusModel.after(with, StatusModel.accept(whole())!!).wish)
    }

    @Test fun aValueThatIsNoTextRefusesTheBroadcastButInTheWishDropsOnlyTheLine() {
        val all: Map<String, Any?> = whole() + refused
        assertEquals(all, StatusModel.texts(all))
        for (k in StatusChannel.KEYS) for (v in listOf(5, true, listOf("up"))) {
            val texts = StatusModel.texts(all + (k to v))
            if (k !in StatusChannel.WISH_KEYS) assertNull(k, texts)
            else assertEquals(StatusModel.accept(whole()), StatusModel.accept(texts!!))
        }
    }

    @Test fun aRefusalIsShownOnlyWhileItIsFresh() {
        val s = StatusModel.accept(whole() + refused)
        val here = StatusAge.THIS_SESSION
        val max = StatusModel.WISH_SHOWN_MAX_MS
        for (ms in listOf(0L, max)) assertEquals(WishRefusal("0x11400600", "not_standing"), StatusModel.refusal(s, here, ms, Heard.RECEIVING))
        for (ms in listOf(-1L, max + 1, null)) assertNull(StatusModel.refusal(s, here, ms, Heard.RECEIVING))
        for (h in listOf(Heard.SILENT, Heard.NEVER)) assertNull(StatusModel.refusal(s, here, 0, h))
        for (a in StatusAge.entries - here) assertNull(StatusModel.refusal(s, a, 0, Heard.RECEIVING))
        assertNull(StatusModel.refusal(StatusModel.accept(whole()), here, 0, Heard.RECEIVING))
        assertNull(StatusModel.refusal(null, here, 0, Heard.RECEIVING))
    }
}
