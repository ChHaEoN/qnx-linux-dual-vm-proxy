package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// JVM tests of the Orin live record's pure model, PC only (hosted CI builds no Android). Every value is a design value
// or a made-up record; nothing here is a result.
class LiveModelTest {

    private fun rec(overspeed: String?, limit: String?, cloud: String?): Map<String, String?> =
        listOf("overspeed" to overspeed, "limit_kmh" to limit, "cloud" to cloud).filter { it.second != null }.toMap()

    @Test fun acceptsEachClosedValue() {
        assertEquals(OrinLive(Live.YES, 50, Live.YES), LiveModel.accept(rec("on", "50", "up")))
        assertEquals(OrinLive(Live.NO, 5, Live.NO), LiveModel.accept(rec("off", "5", "down")))
        assertEquals(OrinLive(Live.NO, 250, Live.NO_DATA), LiveModel.accept(rec("off", "250", "no-data")))
        assertEquals(OrinLive(Live.NO_DATA, null, Live.YES), LiveModel.accept(rec("no-data", null, "up")))
        assertEquals(LiveModel.accept(rec("on", "50", "up")), LiveModel.accept(rec("on", "50", "up") + ("verdict" to "x")))
    }

    @Test fun refusesARecordOffItsRulesWhole() {
        for (r in listOf(
            rec("ON", "50", "up"), rec(null, "50", "up"), rec("on", null, "up"), rec("on", "50", null),
            rec("on", "50", "sideways"), rec("on", "4", "up"), rec("on", "251", "up"), rec("on", "050", "up"),
            rec("on", "50.0", "up"), rec("on", "-50", "up"), rec("on", "", "up"), rec("no-data", "50", "up"),
            rec("on", "9999999999", "up"), emptyMap(),
        )) assertNull("$r", LiveModel.accept(r))
    }

    @Test fun aWarningGoesOutBeforeTheRecordDoes() {
        val on = OrinLive(Live.YES, 50, Live.YES)
        for (age in listOf(0L, 15_000L)) {
            assertEquals(LiveScreen(Heard.RECEIVING, 0, Live.YES, Live.YES, "50 km/h"), LiveModel.screen(on, age, KMH))
        }
        assertEquals(LiveScreen(Heard.RECEIVING, 0, Live.YES, Live.NO_DATA, "NO DATA"), LiveModel.screen(on, 15_001, KMH))
        val off = OrinLive(Live.NO, 50, Live.NO)
        assertEquals(LiveScreen(Heard.RECEIVING, 0, Live.NO, Live.NO, "50 km/h"), LiveModel.screen(off, 25_000, KMH))
    }

    @Test fun anOldRecordSaysHowLongAgoAndNothingElse() {
        val off = OrinLive(Live.NO, 50, Live.YES)
        assertEquals(LiveScreen(Heard.SILENT, 25, Live.NO_DATA, Live.NO_DATA, "NO DATA"), LiveModel.screen(off, 25_001, KMH))
        assertEquals(74L, LiveModel.screen(off, 74_999, KMH).silentS)
        val never = LiveScreen(Heard.NEVER, 0, Live.NO_DATA, Live.NO_DATA, "NO DATA")
        assertEquals(never, LiveModel.screen(null, null, KMH))
        assertEquals(never, LiveModel.screen(off, -1, KMH))
    }

    @Test fun theLimitIsInTheCarsSpeedUnitRoundedDown() {
        fun shown(kmh: Int, unit: Int?) = LiveModel.screen(OrinLive(Live.YES, kmh, Live.YES), 0, unit).limit
        assertEquals(listOf("50 km/h", "50 km/h"), listOf(shown(50, KMH), shown(50, null)))
        assertEquals(listOf("3 mph", "18 mph", "31 mph", "80 mph", "155 mph"), listOf(5, 30, 50, 130, 250).map { shown(it, MPH) })
        assertEquals(listOf("18 km/h", "50 km/h"), listOf(18, 50).map { shown(it, 0x01) })
    }

    @Test fun theSpeedUnitIsTheOneTheCarReads() {
        val e = CockpitTable.entry("0x11400605")
        fun unit(r: Reading) = CockpitModel.speedUnit(mapOf(PropKey(e.propId, e.area) to r))
        assertEquals(MPH, unit(Reading.Int32(MPH)))
        assertNull(unit(Reading.Unavailable))
        assertNull(unit(Reading.Int32(0x30)))
        assertNull(CockpitModel.speedUnit(emptyMap()))
    }

    private companion object {
        const val MPH = 0x90
        const val KMH = 0x91
    }
}
