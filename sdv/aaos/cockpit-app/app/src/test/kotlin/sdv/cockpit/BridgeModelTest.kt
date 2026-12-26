package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// JVM tests of the bridge's beat, PC only (hosted CI builds no Android). Every value is a design value or a made-up
// vehicle value; nothing here is a result.
class BridgeModelTest {

    private val all = setOf("R1", "R2", "R3", "R4", "R5", "R6")
    private val readings: Map<PropKey, Reading> = mapOf(
        PropKey(VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, 0) to Reading.Float32(12.5f),
        PropKey(VhalRows.R4_GEAR_SELECTION, 0) to Reading.Int32(VehicleGear.GEAR_DRIVE),
        PropKey(VhalRows.R5_CURRENT_GEAR, 0) to Reading.Int32(VehicleGear.GEAR_3),
        PropKey(VhalRows.R6_HAZARD_LIGHTS_STATE, 0) to Reading.Int32(VehicleLightState.ON),
        PropKey(0x11400604, 0) to Reading.Int32(0x91),
        PropKey(0x15600503, 0x1) to Reading.Float32(21.5f),
    )

    /** The screen at [now] with a beat whose rows end at 10 000. */
    private fun shown(rows: Set<String>?, now: Long): List<Any> =
        CockpitModel.screen(BridgeModel.live(readings, rows?.let { Beat(it, 10_000) }, now), Aosp.impl3).let {
            listOf(it.speed, it.gearSelected, it.gearCurrent, it.hazard, it.speedUnits, it.temperatureRow1Left)
        }

    private fun gone() =
        listOf("NO DATA", "NO DATA", "NO DATA", Telltale.NO_DATA, "km/h", "21.5 \u00B0C")

    @Test fun aBeatShowsTheRowsItNamesUpToItsEndAndNotOneMillisecondLonger() {
        val want = listOf("45 km/h", "D", "3", Telltale.ON, "km/h", "21.5 \u00B0C")
        for (now in listOf(8_200L, 9_999L, 10_000L)) assertEquals("$now", want, shown(all, now))
        assertEquals(gone(), shown(all, 10_001))
        assertEquals(gone(), shown(null, 0))
        assertEquals(gone(), shown(emptySet(), 0))
        assertFalse(CockpitModel.screen(BridgeModel.live(readings, Beat(all, 10_000), 10_001), Aosp.impl3).hazard.lit)
    }

    @Test fun eachRowGoesByItself() {
        assertEquals(
            listOf("NO DATA", "D", "3", Telltale.ON, "km/h", "21.5 \u00B0C"), shown(all - "R2", 0),
        )
        assertEquals(
            listOf("45 km/h", "D", "3", Telltale.NO_DATA, "km/h", "21.5 \u00B0C"), shown(all - "R6", 0),
        )
        assertEquals(gone().toMutableList().also { it[3] = Telltale.ON }, shown(setOf("R6"), 0))
    }

    @Test fun acceptsOnlyRowNamesOrNone() {
        assertEquals(Beat(setOf("R2", "R6"), 100), BridgeModel.accept("R2.R6", 100, 0))
        assertEquals(Beat(all, 100), BridgeModel.accept("R1.R2.R3.R4.R5.R6", 100, 0))
        assertEquals(Beat(emptySet(), 0), BridgeModel.accept("none", null, 0))
        for (bad in listOf(null, "", "R7", "R0", "R2,R6", "R2.", ".R2", "r2", "R2 R6", "all", "none.R2", "R2\n")) {
            assertNull("$bad", BridgeModel.accept(bad, 100, 0))
        }
    }

    @Test fun aBeatWithNoEndOrOneTooFarAheadOrOneThatHasEndedIsRefused() {
        for (until in listOf(null, -1L, 4_999L, 6_801L, Long.MAX_VALUE)) assertNull("$until", BridgeModel.accept("R2", until, 5_000))
        assertEquals(Beat(setOf("R2"), 6_800), BridgeModel.accept("R2", 6_800, 5_000))
        assertEquals(setOf("R2"), BridgeModel.current(BridgeModel.accept("R2", 5_000, 5_000), 5_000))
        assertEquals(1_800L, BridgeModel.AHEAD_MAX_MS)
    }

    @Test fun theSettingsOpenOnlyWhenTheCarSaysNoOptimisationIsRequired() {
        assertTrue(CockpitModel.mayOpenSettings(false))
        assertFalse(CockpitModel.mayOpenSettings(true))
        assertFalse(CockpitModel.mayOpenSettings(null))
    }

    @Test fun nothingIsWrittenAndNoWritingScreenStaysOpenWhileTheStateIsNotKnown() {
        // no gear in the car: what CarService then says of its restrictions is not a car in park
        for (gone in listOf(null, Reading.Unavailable, Reading.Float32(4f))) {
            assertEquals(null, CockpitModel.restriction(false, gone))
            assertEquals(true, CockpitModel.restriction(true, gone))
        }
        for (said in listOf(true, false, null)) assertEquals(said, CockpitModel.restriction(said, Reading.Int32(4)))
        assertTrue(CockpitModel.mayWrite(false))
        assertFalse(CockpitModel.mayWrite(true))
        assertFalse(CockpitModel.mayWrite(null))
        assertTrue(CockpitModel.mustClose(true, 0))
        assertFalse(CockpitModel.mustClose(false, 60_000))
        for ((ms, want) in listOf(0L to false, 2_999L to false, 3_000L to true, 60_000L to true)) {
            assertEquals("$ms", want, CockpitModel.mustClose(null, ms))
        }
    }

    @Test fun aReturnShowsTheRowsFromBeforeOnlyToTheEndOfTheBeatItLeftWith() {
        val fresh = Beat(all, 99_000)          // a beat after the return: it speaks of values the app has not read yet
        fun back(now: Map<PropKey, Reading>, left: Beat?, atMs: Long, leftMs: Long = 9_000) =
            CockpitModel.screen(BridgeModel.live(BridgeModel.returned(now, readings, left, leftMs, atMs), fresh, atMs), Aosp.impl3)
        val left = Beat(all, 10_000)
        val s = back(emptyMap(), left, 10_000)
        assertEquals(listOf("45 km/h", "D", "3", Telltale.ON, "km/h"), listOf(s.speed, s.gearSelected, s.gearCurrent, s.hazard, s.speedUnits))
        assertEquals("NO DATA", s.temperatureRow1Left)          // the car's own value is read again, not held
        val after = back(emptyMap(), left, 10_001)
        assertEquals(listOf("NO DATA", "NO DATA", "NO DATA", Telltale.NO_DATA, "km/h"),
            listOf(after.speed, after.gearSelected, after.gearCurrent, after.hazard, after.speedUnits))
        assertEquals("NO DATA", back(emptyMap(), null, 9_000).speed)
        assertEquals("D", back(emptyMap(), Beat(setOf("R4"), 10_000), 9_500).gearSelected)
        assertEquals("NO DATA", back(emptyMap(), Beat(setOf("R4"), 10_000), 9_500).gearCurrent)
        assertEquals("km/h", back(emptyMap(), null, 14_000).speedUnits)
        assertEquals("NO DATA", back(emptyMap(), null, 14_001).speedUnits)
        val speed = PropKey(VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, 0)
        assertEquals("NO DATA", back(mapOf(speed to Reading.Unavailable), left, 9_000).speed)
        assertEquals("90 km/h", back(mapOf(speed to Reading.Float32(25.0f)), left, 9_000).speed)
    }

    @Test fun theLinksPagesLineFollowsTheBeatAndNotTheHazard() {
        fun link(rows: Set<String>, now: Long, namedMs: Long?) = BridgeModel.link(Beat(rows, 10_000), now, namedMs)
        val gone = BridgeLink(BridgeState.SILENT, 7)
        assertEquals(BridgeLink(BridgeState.NEVER, 0), BridgeModel.link(null, 0, null))
        assertEquals(BridgeLink(BridgeState.NEVER, 0), link(emptySet(), 0, null))
        for (rows in listOf(all, all - "R6")) assertEquals(BridgeLink(BridgeState.CURRENT, 0), link(rows, 10_000, 500))
        for (rows in listOf(all - "R2", setOf("R6"))) assertEquals(BridgeLink(BridgeState.IN_PART, 0), link(rows, 0, 0))
        assertEquals(gone, link(all, 10_001, 7_900))
        assertEquals(gone, link(emptySet(), 100, 7_900))
    }

    @Test fun theLinkIsCurrentOnlyWithTheSpeedAndBothGears() {
        for (row in listOf("R2", "R4", "R5")) {
            for (rows in listOf(all - row, setOf(row))) {
                assertEquals(row, BridgeLink(BridgeState.IN_PART, 0), BridgeModel.link(Beat(rows, 10_000), 0, 0))
            }
        }
    }
}
