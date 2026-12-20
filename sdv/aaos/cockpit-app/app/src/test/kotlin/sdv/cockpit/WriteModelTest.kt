package sdv.cockpit

import java.util.Locale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

// JVM tests of the pure write model, PC only (hosted CI builds no Android). Every value is a design value or a made-up
// setting; nothing here is a result.
class WriteModelTest {

    // The cockpit table's settable keys, in its order; tests/test_sdv_aaos_app.py holds this list to cockpit_table.py.
    private val tableSettable = listOf(
        "0x1140050e", "0x11400600", "0x11400601", "0x11400602", "0x11400603", "0x11200604",
        "0x15600503:0x1", "0x15600503:0x4",
    )

    private val left = "0x15600503:0x1"
    private val right = "0x15600503:0x4"
    private val speedUnits = "0x11400605"
    private val rowTwo = listOf("0x15600503:0x10", "0x15600503:0x40", "0x15600503:0x20")

    private val bridgeRows = listOf(
        VhalRows.R1_PERF_VEHICLE_SPEED, VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, VhalRows.R3_PERF_STEERING_ANGLE,
        VhalRows.R4_GEAR_SELECTION, VhalRows.R5_CURRENT_GEAR, VhalRows.R6_HAZARD_LIGHTS_STATE,
    )
    private val notWritten = listOf(
        NotWritten.TURN_SIGNAL_STATE, NotWritten.TURN_SIGNAL_LIGHT_STATE, NotWritten.TURN_SIGNAL_SWITCH,
        NotWritten.PARKING_BRAKE_ON, NotWritten.IGNITION_STATE, NotWritten.PERF_REAR_STEERING_ANGLE,
    )

    private fun key(id: Int): String = String.format(Locale.ROOT, "0x%08x", id)

    private fun refused(why: Refusal): WriteResult = WriteResult.Refused(why)

    /** The write model on impl/3's grid, the AVD's config, unless a test names another. */
    private fun plan(k: String, v: Reading, grids: Map<Int, TempGrid> = Aosp.impl3): WriteResult =
        WriteModel.plan(k, v, grids)

    private fun step(k: String, current: Reading?, steps: Int, grids: Map<Int, TempGrid> = Aosp.impl3): WriteResult =
        WriteModel.step(k, current, steps, grids)

    /** Every point of a grid, made from tenths so none is rounded onto it. */
    private fun points(g: TempGrid): List<Float> = (g.lo..g.hi step g.step).map { (it / 10.0).toFloat() }

    /** Every set point on impl/3's grid, 16.0 to 28.0 in 0.5 steps. */
    private fun grid(): List<Float> = points(Aosp.impl3.getValue(0x1))

    private fun anyKind(): List<Reading> =
        listOf(Reading.Int32(4), Reading.Float32(22.0f), Reading.Bool(true), Reading.Unavailable)

    // --- a write only for the table's settable entries ---------------------------------------------------------

    @Test fun theSettableSetIsTheTablesSettableRows() {
        assertEquals(tableSettable, WriteModel.SETTABLE.map { it.key })
        assertEquals(tableSettable, CockpitTable.ENTRIES.filter { it.settable }.map { it.key })
    }

    @Test fun eachAllowedCodeOfEachSettableEnumIsPlannedAsItsOwnWrite() {
        var n = 0
        for (e in WriteModel.SETTABLE.filter { it.kind == Kind.ENUM }) {
            for (code in e.allowed) {
                assertEquals(e.key, WriteResult.Set(e.propId, 0, Reading.Int32(code)),
                    plan(e.key, Reading.Int32(code)))
                n++
            }
        }
        assertEquals(12, n)
    }

    @Test fun theBooleanIsPlannedBothWays() {
        for (v in listOf(true, false)) {
            assertEquals(WriteResult.Set(0x11200604, 0, Reading.Bool(v)),
                plan("0x11200604", Reading.Bool(v)))
        }
    }

    @Test fun everyGridSetPointIsPlannedInBothRowOneAreasUnchanged() {
        assertEquals(25, grid().size)
        for ((k, area) in listOf(left to 0x1, right to 0x4)) {
            for (t in grid()) {
                val r = plan(k, Reading.Float32(t))
                assertEquals("$k $t", WriteResult.Set(0x15600503, area, Reading.Float32(t)), r)
                val sent = ((r as WriteResult.Set).value as Reading.Float32).value
                assertEquals("$k $t", t.toRawBits(), sent.toRawBits())
            }
        }
    }

    @Test fun theSpeedUnitsAreNeverWritten() {
        for (code in listOf(0x01, 0x90, 0x91, 0x03)) {
            assertEquals(refused(Refusal.NOT_SETTABLE), plan(speedUnits, Reading.Int32(code)))
        }
        for (v in anyKind()) assertEquals(refused(Refusal.NOT_SETTABLE), plan(speedUnits, v))
        assertTrue(WriteModel.SETTABLE.none { it.key == speedUnits })
    }

    @Test fun theRowTwoSetPointsAreNeverWritten() {
        for (k in rowTwo) {
            for (t in listOf(16.0f, 22.0f, 28.0f)) {
                assertEquals(k, refused(Refusal.NOT_SETTABLE), plan(k, Reading.Float32(t)))
            }
        }
    }

    // --- never R1-R6, never vhal_map.NOT_WRITTEN ----------------------------------------------------------------

    @Test fun theBridgeRowsAndTheNotWrittenPropertiesAreNotInTheTableSoRefused() {
        for (id in bridgeRows + notWritten) {
            for (v in anyKind()) assertEquals(key(id), refused(Refusal.NOT_SETTABLE), plan(key(id), v))
        }
    }

    @Test fun theBridgeRowsAndTheNotWrittenPropertiesAreRefusedEvenWhereATableMarksThemSettable() {
        val ids = bridgeRows + notWritten
        assertEquals(ids.toSet(), WriteModel.FORBIDDEN)
        val doctored = CockpitTable.ENTRIES + ids.map { Entry(key(it), it, 0, Kind.ENUM, intArrayOf(4), true) }
        for (id in ids) {
            val r = WriteModel.plan(key(id), Reading.Int32(4), Aosp.impl3, doctored)
            assertEquals(key(id), refused(Refusal.FORBIDDEN), r)
        }
        assertEquals(tableSettable, WriteModel.settable(doctored).map { it.key })
    }

    @Test fun anUnknownOrMisshapenKeyIsRefused() {
        val keys = listOf(
            "0x11400604", "", "0x1140050E", " 0x1140050e", "0x1140050e:0x0", "1140050e", "0x15600503",
            "0x15600503:0x2", "0x15600503:0x01", "0x15600503:1", "HVAC_TEMPERATURE_DISPLAY_UNITS",
        )
        for (k in keys) {
            for (v in anyKind()) assertEquals("'$k'", refused(Refusal.NOT_SETTABLE), plan(k, v))
        }
    }

    // --- off the allowlist and of another kind ------------------------------------------------------------------

    @Test fun anEnumCodeOffTheEntrysAllowlistIsRefused() {
        val codes = (-1..0x200).toList() + listOf(Int.MIN_VALUE, Int.MAX_VALUE, 0x10000031)
        for (e in WriteModel.SETTABLE.filter { it.kind == Kind.ENUM }) {
            for (code in codes.filter { it !in e.allowed }) {
                assertEquals("${e.key} $code", refused(Refusal.NOT_ALLOWED),
                    plan(e.key, Reading.Int32(code)))
            }
        }
    }

    @Test fun anotherEntrysCodeIsRefused() {
        // 0x30 is the temperature's Celsius, not a distance; 0x24 a distance's mile, not a fuel volume
        assertEquals(refused(Refusal.NOT_ALLOWED), plan("0x11400600", Reading.Int32(0x30)))
        assertEquals(refused(Refusal.NOT_ALLOWED), plan("0x11400601", Reading.Int32(0x24)))
        assertEquals(refused(Refusal.NOT_ALLOWED), plan("0x1140050e", Reading.Int32(0x91)))
    }

    @Test fun aValueOfAnotherKindIsRefused() {
        for (e in WriteModel.SETTABLE.filter { it.kind == Kind.ENUM }) {
            val code = e.allowed[0]
            for (v in listOf(Reading.Float32(code.toFloat()), Reading.Bool(true), Reading.Unavailable)) {
                assertEquals(e.key, refused(Refusal.WRONG_KIND), plan(e.key, v))
            }
        }
        for (v in listOf(Reading.Int32(0), Reading.Int32(1), Reading.Float32(1.0f), Reading.Unavailable)) {
            assertEquals(refused(Refusal.WRONG_KIND), plan("0x11200604", v))
        }
        for (k in listOf(left, right)) {
            for (v in listOf(Reading.Int32(22), Reading.Bool(false), Reading.Unavailable)) {
                assertEquals(k, refused(Refusal.WRONG_KIND), plan(k, v))
            }
        }
    }

    // --- off the grid, never rounded; not finite ----------------------------------------------------------------

    @Test fun aSetPointOffTheGridIsRefusedNeverRounded() {
        val off = listOf(
            15.5f, 28.5f, 22.3f, 22.25f, 22.45f, 16.05f, 27.95f, 0.0f, -0.0f, -16.0f, 100.0f, 160.0f,
            Float.MIN_VALUE, Float.MAX_VALUE, Math.nextUp(22.5f), Math.nextDown(22.5f),
        )
        for (k in listOf(left, right)) {
            for (t in off) assertEquals("$k $t", refused(Refusal.OFF_GRID), plan(k, Reading.Float32(t)))
        }
    }

    @Test fun aNonFiniteSetPointIsRefused() {
        for (k in listOf(left, right)) {
            for (t in listOf(Float.NaN, Float.POSITIVE_INFINITY, Float.NEGATIVE_INFINITY)) {
                assertEquals("$k $t", refused(Refusal.NOT_FINITE), plan(k, Reading.Float32(t)))
            }
        }
    }

    // --- the step buttons: from the read-back value, by the vehicle's grid's step, never rounded ----------------

    @Test fun aStepMovesTheReadBackSetPointByOneStepOfTheGrid() {
        assertEquals(WriteResult.Set(0x15600503, 0x1, Reading.Float32(23.0f)), step(left, Reading.Float32(22.5f), 1))
        assertEquals(WriteResult.Set(0x15600503, 0x4, Reading.Float32(22.0f)), step(right, Reading.Float32(22.5f), -1))
        assertEquals(WriteResult.Set(0x15600503, 0x1, Reading.Float32(16.5f)), step(left, Reading.Float32(16.0f), 1))
        assertEquals(WriteResult.Set(0x15600503, 0x4, Reading.Float32(27.5f)), step(right, Reading.Float32(28.0f), -1))
        assertEquals(WriteResult.Set(0x15600503, 0x1, Reading.Float32(23.0f)), step(left, Reading.Float32(22.0f), 2))
    }

    @Test fun aStepPastEitherEndOfTheGridIsRefused() {
        assertEquals(refused(Refusal.OFF_GRID), step(left, Reading.Float32(28.0f), 1))
        assertEquals(refused(Refusal.OFF_GRID), step(right, Reading.Float32(16.0f), -1))
        assertEquals(refused(Refusal.OFF_GRID), step(left, Reading.Float32(27.5f), 2))
    }

    @Test fun aStepFromAReadBackOffTheGridIsRefusedNotRoundedOntoIt() {
        for (t in listOf(22.3f, 22.25f, 15.0f, 29.0f, 15.5f, 28.5f, Math.nextDown(16.0f), Math.nextUp(15.5f))) {
            for (d in listOf(1, -1)) {
                assertEquals("$t $d", refused(Refusal.OFF_GRID), step(left, Reading.Float32(t), d))
            }
        }
    }

    @Test fun aStepWithoutAReadBackSetPointIsRefused() {
        for (current in listOf(null, Reading.Unavailable, Reading.Int32(22), Reading.Bool(true))) {
            assertEquals("$current", refused(Refusal.NO_VALUE), step(left, current, 1))
        }
        assertEquals(refused(Refusal.NOT_FINITE), step(left, Reading.Float32(Float.NaN), 1))
    }

    @Test fun aStepOnAnotherRowIsRefused() {
        for (k in rowTwo + speedUnits + key(VhalRows.R4_GEAR_SELECTION) + "0x11400604") {
            assertEquals(k, refused(Refusal.NOT_SETTABLE), step(k, Reading.Float32(22.0f), 1))
        }
        assertEquals(refused(Refusal.WRONG_KIND), step("0x11400600", Reading.Float32(22.0f), 1))
        assertEquals(refused(Refusal.WRONG_KIND), step("0x11200604", Reading.Float32(22.0f), 1))
    }

    // --- the grid is the vehicle's, from HVAC_TEMPERATURE_SET's config; no grid, no write --------------------

    @Test fun everyPointOfImplCurrentsGridIsPlannedInBothRowOneAreasUnchanged() {
        val pts = points(Aosp.implCurrent.getValue(0x1))
        assertEquals(31, pts.size)
        for ((k, area) in listOf(left to 0x1, right to 0x4)) {
            for (t in pts) {
                val r = plan(k, Reading.Float32(t), Aosp.implCurrent)
                assertEquals("$k $t", WriteResult.Set(0x15600503, area, Reading.Float32(t)), r)
            }
        }
    }

    @Test fun onImplCurrentTheVehiclesGridDecidesNotTheTables() {
        for (k in listOf(left, right)) {
            // below impl/current's 17.5
            for (t in listOf(16.0f, 16.5f, 17.0f)) {
                assertEquals("$k $t", refused(Refusal.OFF_GRID), plan(k, Reading.Float32(t), Aosp.implCurrent))
            }
            // on impl/current's
            assertEquals(WriteResult.Set(0x15600503, if (k == left) 0x1 else 0x4, Reading.Float32(30.0f)),
                plan(k, Reading.Float32(30.0f), Aosp.implCurrent))
        }
    }

    @Test fun theTrialStepsAtTheBottomTheMiddleAndTheTopOfEachGrid() {
        // the trial values of the vehicle-conformance tests: one step up, or one down at the top
        val cases = listOf(
            Triple(Aosp.impl3, 16.0f, 16.5f), Triple(Aosp.impl3, 22.0f, 22.5f), Triple(Aosp.impl3, 27.5f, 28.0f),
            Triple(Aosp.implCurrent, 17.5f, 18.0f), Triple(Aosp.implCurrent, 25.0f, 25.5f),
            Triple(Aosp.implCurrent, 32.0f, 32.5f),
            Triple(Aosp.step3, 16.0f, 16.3f), Triple(Aosp.step3, 22.0f, 22.3f), Triple(Aosp.step3, 27.7f, 28.0f),
        )
        for ((g, from, to) in cases) {
            assertEquals("$from", WriteResult.Set(0x15600503, 0x4, Reading.Float32(to)),
                step(right, Reading.Float32(from), 1, g))
            assertEquals("$to", WriteResult.Set(0x15600503, 0x4, Reading.Float32(from)),
                step(right, Reading.Float32(to), -1, g))
        }
        val tops = listOf(Aosp.impl3 to 28.0f, Aosp.implCurrent to 32.5f, Aosp.step3 to 28.0f)
        for ((g, top) in tops) assertEquals("$top", refused(Refusal.OFF_GRID), step(left, Reading.Float32(top), 1, g))
    }

    @Test fun aGridOfStep3IsSteppedAndPlannedAsBinary32() {
        val g = Aosp.step3
        val up = step(left, Reading.Float32(16.3f), 1, g) as WriteResult.Set
        assertEquals((166 / 10.0).toFloat().toRawBits(), (up.value as Reading.Float32).value.toRawBits())
        val down = step(left, Reading.Float32(28.0f), -1, g)
        assertEquals(WriteResult.Set(0x15600503, 0x1, Reading.Float32(27.7f)), down)
        assertEquals(refused(Refusal.OFF_GRID), plan(left, Reading.Float32(16.5f), g))
        assertEquals(refused(Refusal.OFF_GRID), step(left, Reading.Float32(16.5f), 1, g))
        for (v in listOf(Math.nextUp(16.3f), Math.nextDown(16.3f))) {
            assertEquals("$v", refused(Refusal.OFF_GRID), plan(left, Reading.Float32(v), g))
        }
    }

    @Test fun withNoGridEveryTapOnASetPointIsRefusedNoRange() {
        for (k in listOf(left, right)) {
            for (t in listOf(16.0f, 22.0f, 28.0f, 17.5f, 32.5f, Float.NaN, Float.POSITIVE_INFINITY)) {
                assertEquals("$k $t", refused(Refusal.NO_RANGE), plan(k, Reading.Float32(t), emptyMap()))
                for (d in listOf(1, -1)) {
                    assertEquals("$k $t", refused(Refusal.NO_RANGE), step(k, Reading.Float32(t), d, emptyMap()))
                }
            }
            // before the config is read there is no reading either: still NO_RANGE, the range comes first
            for (current in listOf(null, Reading.Unavailable)) {
                assertEquals("$k", refused(Refusal.NO_RANGE), step(k, current, 1, emptyMap()))
            }
            // a value of another kind is still that; a row the app never writes is still refused as before
            assertEquals(refused(Refusal.WRONG_KIND), plan(k, Reading.Int32(22), emptyMap()))
        }
        for (k in rowTwo) assertEquals(k, refused(Refusal.NOT_SETTABLE), plan(k, Reading.Float32(22.0f), emptyMap()))
        assertEquals(refused(Refusal.WRONG_KIND), step("0x11400600", Reading.Float32(22.0f), 1, emptyMap()))
    }

    @Test fun eachSetPointIsPlannedOnItsOwnAreasGrid() {
        val onlyLeft = mapOf(0x1 to Aosp.impl3.getValue(0x1))
        val l = plan(left, Reading.Float32(22.0f), onlyLeft)
        assertEquals(WriteResult.Set(0x15600503, 0x1, Reading.Float32(22.0f)), l)
        assertEquals(refused(Refusal.NO_RANGE), plan(right, Reading.Float32(22.0f), onlyLeft))
        assertEquals(refused(Refusal.NO_RANGE), step(right, Reading.Float32(22.0f), 1, onlyLeft))
        val mixed = mapOf(0x1 to Aosp.impl3.getValue(0x1), 0x4 to Aosp.implCurrent.getValue(0x4))
        assertEquals(refused(Refusal.OFF_GRID), plan(left, Reading.Float32(30.0f), mixed))
        val r = plan(right, Reading.Float32(30.0f), mixed)
        assertEquals(WriteResult.Set(0x15600503, 0x4, Reading.Float32(30.0f)), r)
    }

    @Test fun theDisplayUnitsAndTheBooleanTakeNoGrid() {
        for (e in WriteModel.SETTABLE.filter { it.kind != Kind.TEMP }) {
            for (c in WriteModel.choices(e)) {
                assertEquals(e.key, WriteResult.Set(e.propId, e.area, c), plan(e.key, c, emptyMap()))
            }
        }
    }

    @Test fun inFahrenheitTheButtonsStillStepTheCelsiusGrid() {
        // the display shows Fahrenheit; the write is the next Celsius grid point, and the screen shows it converted
        val f = PropKey(0x1140050e, 0) to Reading.Int32(0x31)
        val from = Reading.Float32(22.0f)
        assertEquals("71.6 \u00B0F",
            CockpitModel.screen(mapOf(PropKey(0x15600503, 0x1) to from, f), null, Aosp.impl3).temperatureRow1Left)
        val w = step(left, from, 1) as WriteResult.Set
        assertEquals(Reading.Float32(22.5f), w.value)
        assertEquals("72.5 \u00B0F",
            CockpitModel.screen(mapOf(PropKey(0x15600503, 0x1) to w.value, f), null, Aosp.impl3).temperatureRow1Left)
    }

    // --- the settings screen's choices --------------------------------------------------------------------------

    @Test fun theChoicesAreTheEntrysAllowedValuesAndEachIsPlanned() {
        for (e in WriteModel.SETTABLE) {
            val choices = WriteModel.choices(e)
            val want: List<Reading> = when (e.kind) {
                Kind.ENUM -> e.allowed.map { Reading.Int32(it) }
                Kind.BOOL -> listOf(Reading.Bool(true), Reading.Bool(false))
                Kind.TEMP -> emptyList()
            }
            assertEquals(e.key, want, choices)
            for (c in choices) assertEquals(e.key, WriteResult.Set(e.propId, e.area, c), plan(e.key, c))
        }
    }
}
