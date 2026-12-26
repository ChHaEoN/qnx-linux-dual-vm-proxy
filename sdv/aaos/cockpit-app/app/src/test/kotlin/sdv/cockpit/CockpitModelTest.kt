package sdv.cockpit

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * HVAC_TEMPERATURE_SET's two reference configs in AOSP 17, as the app's tests use them: impl/3's (the AVD's; expected
 * on the Pi 5, not read there) and impl/current's (Google's images; every area's limits are 17.5 and
 * 32.5). The same cases as tests/test_sdv_vhal_conformance.py's. Design values, not a result.
 */
internal object Aosp {
    val IMPL3: List<Int> = listOf(160, 280, 5, 608, 824, 9)
    val IMPL_CURRENT: List<Int> = listOf(175, 325, 5, 600, 900, 10)
    val ROW1: IntArray = intArrayOf(0x1, 0x4)

    /** The row-1 grids of [array] whose two areas both print [limits] (null: neither area listed). */
    fun grids(array: List<Int>?, limits: AreaLimits?): Map<Int, TempGrid> =
        TempGrid.byArea(array, if (limits == null) emptyMap() else mapOf(0x1 to limits, 0x4 to limits), ROW1)

    val impl3: Map<Int, TempGrid> = grids(IMPL3, AreaLimits(16.0f, 28.0f))
    val implCurrent: Map<Int, TempGrid> = grids(IMPL_CURRENT, AreaLimits(17.5f, 32.5f))
    val step3: Map<Int, TempGrid> = grids(listOf(160, 280, 3), null)

    /** A grid's lo, hi and step, or null for none. */
    fun triple(g: TempGrid?): List<Int>? = g?.let { listOf(it.lo, it.hi, it.step) }
}

// JVM tests of the pure model, PC only (hosted CI builds no Android). Every value is a design value or a made-up
// vehicle value; nothing here is a result.
class CockpitModelTest {

    private val speed = PropKey(VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, 0)
    private val gearSel = PropKey(VhalRows.R4_GEAR_SELECTION, 0)
    private val gearCur = PropKey(VhalRows.R5_CURRENT_GEAR, 0)
    private val hazard = PropKey(VhalRows.R6_HAZARD_LIGHTS_STATE, 0)
    private val tempUnits = PropKey(0x1140050e, 0)
    private val speedUnits = PropKey(0x11400604, 0)    // CarPropertyManager's id; the table's key is 0x11400605
    private val consumption = PropKey(0x11200604, 0)
    private val left = PropKey(0x15600503, 0x1)
    private val right = PropKey(0x15600503, 0x4)

    private fun screen(
        vararg r: Pair<PropKey, Reading>,
        grids: Map<Int, TempGrid> = Aosp.impl3,
    ) =
        CockpitModel.screen(mapOf(*r), grids)

    private fun texts(s: Screen): List<String> = listOf(
        s.speed, s.gearSelected, s.gearCurrent, s.temperatureUnits, s.distanceUnits, s.fuelVolumeUnits,
        s.tirePressureUnits, s.evBatteryUnits, s.fuelConsumptionUnits, s.speedUnits, s.temperatureRow1Left,
        s.temperatureRow1Right,
    )

    private fun gearCodes(): List<Int> = listOf(
        VehicleGear.GEAR_UNKNOWN, VehicleGear.GEAR_NEUTRAL, VehicleGear.GEAR_REVERSE, VehicleGear.GEAR_PARK,
        VehicleGear.GEAR_DRIVE, VehicleGear.GEAR_1, VehicleGear.GEAR_2, VehicleGear.GEAR_3, VehicleGear.GEAR_4,
        VehicleGear.GEAR_5, VehicleGear.GEAR_6, VehicleGear.GEAR_7, VehicleGear.GEAR_8, VehicleGear.GEAR_9,
    )

    // --- each VehicleGear code to one label, GEAR_PARK included, on both rows ------------------------------------

    @Test fun eachGearCodeHasOneLabelOnBothRows() {
        val labels = gearCodes().map { code ->
            val s = screen(gearSel to Reading.Int32(code), gearCur to Reading.Int32(code))
            assertEquals(s.gearSelected, s.gearCurrent)
            assertNotEquals(CockpitModel.NO_DATA, s.gearSelected)
            assertNotEquals(CockpitModel.NOT_IN_TABLE, s.gearSelected)
            s.gearSelected
        }
        assertEquals(labels.size, labels.toSet().size)
        assertEquals(gearCodes().toSet(), CockpitModel.GEAR_LABELS.keys)
    }

    @Test fun theGearLabels() {
        fun g(code: Int) = screen(gearCur to Reading.Int32(code)).gearCurrent
        assertEquals("P", g(VehicleGear.GEAR_PARK))
        assertEquals("R", g(VehicleGear.GEAR_REVERSE))
        assertEquals("N", g(VehicleGear.GEAR_NEUTRAL))
        assertEquals("D", g(VehicleGear.GEAR_DRIVE))
        assertEquals("1", g(VehicleGear.GEAR_1))
        assertEquals("2", g(VehicleGear.GEAR_2))
        assertEquals("3", g(VehicleGear.GEAR_3))
        assertEquals("4", g(VehicleGear.GEAR_4))
        assertEquals("5", g(VehicleGear.GEAR_5))
        assertEquals("6", g(VehicleGear.GEAR_6))
        assertEquals("7", g(VehicleGear.GEAR_7))
        assertEquals("8", g(VehicleGear.GEAR_8))
        assertEquals("9", g(VehicleGear.GEAR_9))
        assertEquals("UNKNOWN", g(VehicleGear.GEAR_UNKNOWN))
    }

    @Test fun aGearCodeOutsideVehicleGearIsNotInTheTable() {
        for (code in listOf(0x3, 0x2000, -1)) {
            assertEquals(CockpitModel.NOT_IN_TABLE, screen(gearSel to Reading.Int32(code)).gearSelected)
        }
    }

    // --- the speed in the unit VEHICLE_SPEED_DISPLAY_UNITS reads, from R2's m/s, never less than received ---------

    /** The table the cluster's tests read too: the received binary32's bits, its decimal, the unit, the number shown. */
    @Test fun theShownSpeedIsTheSharedTables() {
        val rows = File("../../../../tests/fixtures/cluster/shown-speed.txt").readLines().filter { !it.startsWith("#") }
        assertEquals(36, rows.size)
        val unit = mapOf("km/h" to 0x91, "mph" to 0x90)
        for (row in rows) {
            val (bits, text, name, shown) = row.split("\t")
            val v = Float.fromBits(bits.toLong(16).toInt())
            assertEquals(row, text.toFloat(), v)
            val s = screen(speed to Reading.Float32(v), speedUnits to Reading.Int32(unit.getValue(name)))
            assertEquals(row, "$shown $name", s.speed)
        }
    }

    @Test fun theSpeedIsInKilometresPerHourEvenWhereTheCarReadsMetresPerSecond() {
        val s = screen(speed to Reading.Float32(10.0f), speedUnits to Reading.Int32(0x01))
        assertEquals("36 km/h", s.speed)
        assertEquals("km/h", s.speedUnits)
        assertTrue("m/s" !in CockpitModel.UNIT_NAMES.values)
    }

    @Test fun theSpeedIsInKilometresPerHourWhenTheUnitIsNotKnown() {
        val v = speed to Reading.Float32(10.0f)
        assertEquals("36 km/h", screen(v).speed)
        assertEquals("36 km/h", screen(v, speedUnits to Reading.Unavailable).speed)
        val off = screen(v, speedUnits to Reading.Int32(0x92))
        assertEquals("36 km/h", off.speed)
        assertEquals(CockpitModel.NOT_IN_TABLE, off.speedUnits)
    }

    @Test fun aSpeedInReverseIsShownWithNoSign() {
        assertEquals("36 km/h", screen(speed to Reading.Float32(-10.0f)).speed)
        assertEquals("0 km/h", screen(speed to Reading.Float32(-0.0f)).speed)
    }

    // --- temperatures shown in the display unit, held in Celsius -----------------------------------------------

    @Test fun theTemperatureInEachDisplayUnit() {
        val t = left to Reading.Float32(21.5f)
        assertEquals("21.5 \u00B0C", screen(t, tempUnits to Reading.Int32(0x30)).temperatureRow1Left)
        assertEquals("70.7 \u00B0F", screen(t, tempUnits to Reading.Int32(0x31)).temperatureRow1Left)
        assertEquals("21.5 \u00B0C", screen(t).temperatureRow1Left)
        assertEquals("16.0 \u00B0C", screen(right to Reading.Float32(16.0f)).temperatureRow1Right)
        val f = screen(right to Reading.Float32(28.0f), tempUnits to Reading.Int32(0x31))
        assertEquals("82.4 \u00B0F", f.temperatureRow1Right)
    }

    @Test fun aTemperatureOffTheGridIsNotInTheTable() {
        for (c in listOf(15.5f, 28.5f, 21.3f, 21.25f, 21.52f, 16.01f, Float.NaN, Float.POSITIVE_INFINITY)) {
            val s = screen(left to Reading.Float32(c))
            assertEquals(c.toString(), CockpitModel.NOT_IN_TABLE, s.temperatureRow1Left)
        }
        for (c in listOf(16.0f, 16.5f, 22.0f, 27.5f, 28.0f)) {
            assertTrue(c.toString(), Aosp.impl3.getValue(0x1).onGrid(c))
        }
    }

    // --- the set points on the vehicle's grid, from HVAC_TEMPERATURE_SET's config ----------------------------

    @Test fun onImplCurrentTheVehiclesGridDecidesNotTheTables() {
        val g = Aosp.implCurrent
        for ((c, want) in listOf(17.5f to "17.5 \u00B0C", 30.0f to "30.0 \u00B0C", 32.5f to "32.5 \u00B0C")) {
            assertEquals(want, screen(left to Reading.Float32(c), grids = g).temperatureRow1Left)
            assertEquals(want, screen(right to Reading.Float32(c), grids = g).temperatureRow1Right)
        }
        // 16.0 and 17.0 are below impl/current's 17.5; 33.0 is above its 32.5
        for (c in listOf(16.0f, 17.0f, 33.0f, 18.2f)) {
            val s = screen(left to Reading.Float32(c), grids = g)
            assertEquals(c.toString(), CockpitModel.NOT_IN_TABLE, s.temperatureRow1Left)
        }
        val f = screen(right to Reading.Float32(32.5f), tempUnits to Reading.Int32(0x31), grids = g)
        assertEquals("90.0 \u00B0F", f.temperatureRow1Right)
    }

    /** The car's own Fahrenheit points by the step index, as HVAC_TEMPERATURE_SET's reference asks, never 9 / 5 + 32. */
    @Test fun theFahrenheitSetPointsAreTheConfigArraysOwn() {
        fun shown(array: List<Int>, c: Float) = screen(
            left to Reading.Float32(c), tempUnits to Reading.Int32(0x31), grids = Aosp.grids(array, null),
        ).temperatureRow1Left
        val documented = listOf(160, 280, 5, 605, 845, 10)        // the reference page's example
        for ((array, c, want) in listOf(
            Triple(Aosp.IMPL_CURRENT, 17.5f, "60.0"), Triple(Aosp.IMPL_CURRENT, 20.0f, "65.0"),
            Triple(Aosp.IMPL_CURRENT, 32.5f, "90.0"), Triple(Aosp.IMPL3, 16.0f, "60.8"),
            Triple(Aosp.IMPL3, 21.5f, "70.7"), Triple(Aosp.IMPL3, 28.0f, "82.4"),
            Triple(documented, 16.0f, "60.5"), Triple(documented, 28.0f, "84.5"),
        )) assertEquals("$array $c", "$want \u00B0F", shown(array, c))
    }

    /** No Fahrenheit point of the car's own: the value it holds, in Celsius, and no computed one. */
    @Test fun withNoFahrenheitPointOfTheCarsTheSetPointStaysInCelsius() {
        fun shown(array: List<Int>, c: Float) = screen(
            left to Reading.Float32(c), tempUnits to Reading.Int32(0x31), grids = Aosp.grids(array, null),
        ).temperatureRow1Left
        assertEquals("21.5 \u00B0C", shown(listOf(160, 280, 5), 21.5f))
        val shorter = listOf(160, 280, 5, 600, 700, 10)           // 11 Fahrenheit points for 25 Celsius ones
        assertEquals("70.0 \u00B0F", shown(shorter, 21.0f))
        assertEquals("21.5 \u00B0C", shown(shorter, 21.5f))
    }

    @Test fun aGridOfStep3HoldsItsSetPointsAsBinary32() {
        val g = Aosp.step3
        assertEquals("16.3 \u00B0C", screen(left to Reading.Float32(16.3f), grids = g).temperatureRow1Left)
        assertEquals("27.7 \u00B0C", screen(right to Reading.Float32(27.7f), grids = g).temperatureRow1Right)
        for (c in listOf(16.5f, 22.5f, Math.nextUp(16.3f), Math.nextDown(16.3f))) {
            val s = screen(left to Reading.Float32(c), grids = g)
            assertEquals(c.toString(), CockpitModel.NOT_IN_TABLE, s.temperatureRow1Left)
        }
    }

    @Test fun withNoGridASetPointIsNotInTheTableNeverJudgedByAGridOfTheAppsOwn() {
        for (c in listOf(16.0f, 22.0f, 28.0f, 17.5f, 32.5f)) {
            val s = screen(left to Reading.Float32(c), right to Reading.Float32(c), grids = emptyMap())
            assertEquals(c.toString(), CockpitModel.NOT_IN_TABLE, s.temperatureRow1Left)
            assertEquals(c.toString(), CockpitModel.NOT_IN_TABLE, s.temperatureRow1Right)
        }
        // no reading is still NO DATA, with a grid or without one
        val none = screen(right to Reading.Unavailable, grids = emptyMap())
        assertEquals(CockpitModel.NO_DATA, none.temperatureRow1Left)
        assertEquals(CockpitModel.NO_DATA, none.temperatureRow1Right)
    }

    @Test fun eachSideIsJudgedByItsOwnAreasGrid() {
        val onlyLeft = mapOf(0x1 to Aosp.impl3.getValue(0x1))
        val s = screen(left to Reading.Float32(22.0f), right to Reading.Float32(22.0f), grids = onlyLeft)
        assertEquals("22.0 \u00B0C", s.temperatureRow1Left)
        assertEquals(CockpitModel.NOT_IN_TABLE, s.temperatureRow1Right)
        val mixed = mapOf(0x1 to Aosp.impl3.getValue(0x1), 0x4 to Aosp.implCurrent.getValue(0x4))
        val m = screen(left to Reading.Float32(30.0f), right to Reading.Float32(30.0f), grids = mixed)
        assertEquals(CockpitModel.NOT_IN_TABLE, m.temperatureRow1Left)
        assertEquals("30.0 \u00B0C", m.temperatureRow1Right)
    }

    // G1 and G2, the configArray's form (the cases of test_g1_g2_* in tests/test_sdv_vhal_conformance.py)

    @Test fun aWellFormedConfigArrayGivesItsCelsiusTriple() {
        val cases = listOf(
            listOf(160, 280, 5) to listOf(160, 280, 5),
            Aosp.IMPL3 to listOf(160, 280, 5),
            Aosp.IMPL_CURRENT to listOf(175, 325, 5),
            listOf(160, 280, 3) to listOf(160, 280, 3),
            listOf(-400, 400, 5) to listOf(-400, 400, 5),
        )
        for ((arr, want) in cases) assertEquals(arr.toString(), want, Aosp.triple(TempGrid.of(arr)))
    }

    @Test fun aConfigArrayNotWellFormedGivesNoGrid() {
        val cases: List<List<Int>?> = listOf(
            null, emptyList(), listOf(160, 280), listOf(160, 280, 5, 608), listOf(160, 280, 5, 608, 824, 9, 1),
            listOf(160, 280, 5, 608, 824, 9, 160, 280, 5), listOf(160, 280, 0), listOf(160, 280, -5),
            listOf(280, 160, 5), listOf(160, 160, 5), listOf(160, 283, 5), listOf(160, 280, 5, 608, 824, 0),
            listOf(160, 280, 5, 824, 608, 9), listOf(160, 280, 5, 608, 824, 7), listOf(160, 280, 5, 608, 608, 9),
            listOf(Int.MIN_VALUE, Int.MAX_VALUE, 2), listOf(Int.MIN_VALUE, Int.MAX_VALUE, Int.MIN_VALUE),
        )
        for (arr in cases) {
            assertNull(arr.toString(), TempGrid.of(arr))
            assertNull(arr.toString(), TempGrid.forArea(arr, null))
            assertEquals(arr.toString(), emptyMap<Int, TempGrid>(), Aosp.grids(arr, AreaLimits(16.0f, 28.0f)))
            assertEquals(arr.toString(), emptyMap<Int, TempGrid>(), Aosp.grids(arr, null))
        }
        // a span past Int's range is still a multiple of its step: computed in Long, never wrapped (2^32 - 1 is a
        // multiple of 3; wrapped to -1 it would not be)
        assertEquals(listOf(Int.MIN_VALUE + 1, Int.MAX_VALUE, 2),
            Aosp.triple(TempGrid.of(listOf(Int.MIN_VALUE + 1, Int.MAX_VALUE, 2))))
        assertEquals(listOf(Int.MIN_VALUE, Int.MAX_VALUE, 3),
            Aosp.triple(TempGrid.of(listOf(Int.MIN_VALUE, Int.MAX_VALUE, 3))))
    }

    // G3, an area's limits (the area cases of test_c6_* in tests/test_sdv_vhal_conformance.py)

    @Test fun anAreasLimitsAtTheGridsEndsOrAbsentKeepTheConfigArraysTriple() {
        val keep = listOf(
            AreaLimits(16.0f, 28.0f), AreaLimits(null, null), AreaLimits(0.0f, 0.0f), AreaLimits(-0.0f, 0.0f),
            AreaLimits(0.0f, -0.0f),
        )
        for (l in keep) assertEquals(l.toString(), listOf(160, 280, 5), Aosp.triple(TempGrid.forArea(Aosp.IMPL3, l)))
        // an area the config does not list takes the configArray's triple, as in those tests
        assertEquals(listOf(160, 280, 5), Aosp.triple(TempGrid.forArea(Aosp.IMPL3, null)))
        // impl/current's config: every area's limits are 17.5 and 32.5, equal to the configArray's ends
        assertEquals(listOf(175, 325, 5), Aosp.triple(TempGrid.forArea(Aosp.IMPL_CURRENT, AreaLimits(17.5f, 32.5f))))
        assertEquals(setOf(0x1, 0x4), Aosp.implCurrent.keys)
        assertEquals(setOf(0x1, 0x4), Aosp.impl3.keys)
    }

    @Test fun anAreasLimitsOffTheGridsEndsGiveNoGrid() {
        val off = listOf(
            AreaLimits(0.0f, 28.0f), AreaLimits(16.0f, 0.0f), AreaLimits(28.0f, 28.0f), AreaLimits(16.0f, 16.0f),
            AreaLimits(16.5f, 28.0f), AreaLimits(16.0f, 27.5f), AreaLimits(28.0f, 16.0f), AreaLimits(16.0f, null),
            AreaLimits(null, 28.0f), AreaLimits(Float.NaN, 28.0f), AreaLimits(16.0f, Float.POSITIVE_INFINITY),
            AreaLimits(17.5f, 32.5f),
        )
        for (l in off) assertNull(l.toString(), TempGrid.forArea(Aosp.IMPL3, l))
        assertNull(TempGrid.forArea(Aosp.IMPL_CURRENT, AreaLimits(17.5f, 28.0f)))
        assertNull(TempGrid.forArea(Aosp.IMPL_CURRENT, AreaLimits(16.0f, 28.0f)))
    }

    @Test fun anAreasLimitsAreComparedAsBinary32() {
        val arr = listOf(161, 281, 5)
        assertEquals(listOf(161, 281, 5), Aosp.triple(TempGrid.forArea(arr, AreaLimits(16.1f, 28.1f))))
        assertNull(TempGrid.forArea(arr, AreaLimits(Math.nextUp(16.1f), 28.1f)))
        assertNull(TempGrid.forArea(arr, AreaLimits(16.1f, Math.nextDown(28.1f))))
        assertNull(TempGrid.forArea(listOf(0, 100, 5), AreaLimits(-0.0f, 10.0f)))
    }

    @Test fun onlyTheAreaWhoseLimitsFailLosesItsGridAndAnAreaNotListedKeepsTheTriple() {
        val limits = mapOf(0x1 to AreaLimits(16.0f, 28.0f), 0x4 to AreaLimits(16.0f, 27.5f))
        val g = TempGrid.byArea(Aosp.IMPL3, limits, Aosp.ROW1)
        assertEquals(setOf(0x1), g.keys)
        assertEquals(listOf(160, 280, 5), Aosp.triple(g[0x1]))
        val notListed = TempGrid.byArea(Aosp.IMPL3, mapOf(0x4 to AreaLimits(16.0f, 28.0f)), Aosp.ROW1)
        assertEquals(setOf(0x1, 0x4), notListed.keys)
        // only the areas asked for, whatever else the config lists
        assertEquals(setOf(0x4), TempGrid.byArea(Aosp.IMPL3, emptyMap(), intArrayOf(0x4)).keys)
    }

    @Test fun aLimitOfAnotherTypeThanFloatIsNotTakenAsAbsent() {
        assertEquals(AreaLimits(16.0f, 28.0f), AreaLimits.of(16.0f, 28.0f))
        assertEquals(AreaLimits(null, null), AreaLimits.of(null, null))
        val odd = AreaLimits.of(16, 28.0f)
        assertTrue(odd.min!!.isNaN())
        assertNull(TempGrid.forArea(Aosp.IMPL3, odd))
        assertNull(TempGrid.forArea(Aosp.IMPL3, AreaLimits.of(16.0f, 28.0)))
        assertNull(TempGrid.forArea(Aosp.IMPL3, AreaLimits.of(16.0f, null)))
    }

    // G4, a value on the grid (the cases of test_g4_* in tests/test_sdv_vhal_conformance.py on (160, 280, 3))

    @Test fun aValueIsOnTheGridOnlyAsTOver10InBinary32() {
        val g = TempGrid.of(listOf(160, 280, 3))!!
        val on = listOf(16.3f to 163, 16.6f to 166, 28.0f to 280, 16.0f to 160, 27.7f to 277)
        for ((v, t) in on) {
            assertEquals(v.toString(), t, g.tenths(v))
            assertTrue(v.toString(), g.onGrid(v))
        }
        // a low end not exact in binary32: 16.3f * 10 floors to 162, so the prefilter's margin keeps 163 on the grid
        assertEquals(163, TempGrid.of(listOf(163, 283, 5))!!.tenths(16.3f))
        val off = listOf(
            16.5f, 15.7f, 28.3f, Float.NaN, Float.POSITIVE_INFINITY, Float.NEGATIVE_INFINITY, Float.MAX_VALUE,
            -Float.MAX_VALUE, Math.nextUp(16.3f), Math.nextDown(16.3f), -0.0f, 0.0f, Float.MIN_VALUE,
        )
        for (v in off) {
            assertNull(v.toString(), g.tenths(v))
            assertFalse(v.toString(), g.onGrid(v))
        }
        val z = TempGrid.of(listOf(-30, 30, 3))!!
        assertEquals(0, z.tenths(0.0f))
        assertNull(z.tenths(-0.0f))
        assertEquals(-30, z.tenths(-3.0f))
        assertEquals(-3, z.tenths(-0.3f))
        assertNull(z.tenths(-3.3f))
        val c = Aosp.implCurrent.getValue(0x1)
        for ((v, t) in listOf(17.5f to 175, 18.0f to 180, 32.5f to 325)) {
            assertEquals(v.toString(), t, c.tenths(v))
            assertTrue(v.toString(), c.onGrid(v))
        }
        for (v in listOf(17.0f, 33.0f, 18.2f, Math.nextUp(17.5f), Math.nextDown(32.5f))) {
            assertNull(v.toString(), c.tenths(v))
            assertFalse(v.toString(), c.onGrid(v))
        }
    }

    @Test fun everyGridPointOfBothConfigsIsOnItsGridAndNoOtherTenth() {
        for ((g, n) in listOf(Aosp.impl3.getValue(0x1) to 25, Aosp.implCurrent.getValue(0x4) to 31)) {
            var on = 0
            for (t in g.lo - 20..g.hi + 20) {
                val v = (t / 10.0).toFloat()
                val want = t >= g.lo && t <= g.hi && (t - g.lo) % g.step == 0
                assertEquals("$t", if (want) t else null, g.tenths(v))
                if (want) on++
            }
            assertEquals(n, on)
        }
    }

    @Test fun aNonFiniteSpeedIsNoData() {
        for (v in listOf(Float.NaN, Float.POSITIVE_INFINITY, Float.NEGATIVE_INFINITY)) {
            assertEquals(v.toString(), CockpitModel.NO_DATA, screen(speed to Reading.Float32(v)).speed)
        }
    }

    @Test fun onlyRowOneIsShownAndEachSideFromItsOwnArea() {
        val s = screen(left to Reading.Float32(18.0f), PropKey(0x15600503, 0x10) to Reading.Float32(25.0f))
        assertEquals("18.0 \u00B0C", s.temperatureRow1Left)
        assertEquals(CockpitModel.NO_DATA, s.temperatureRow1Right)
    }

    // --- the seven display units -----------------------------------------------------------------------------

    @Test fun everyAllowedUnitCodeHasItsOwnName() {
        for (e in CockpitTable.ENTRIES.filter { it.kind == Kind.ENUM }) {
            val names = e.allowed.map { code ->
                val name = CockpitModel.unitText(e, Reading.Int32(code))
                assertNotEquals(CockpitModel.NO_DATA, name)
                assertNotEquals(CockpitModel.NOT_IN_TABLE, name)
                name
            }
            assertEquals(e.key, names.size, names.toSet().size)
        }
        val all = CockpitTable.ENTRIES.filter { it.kind == Kind.ENUM }.flatMap { it.allowed.toList() }.toSet()
        assertEquals(all, CockpitModel.UNIT_NAMES.keys)
    }

    @Test fun aUnitCodeNotAllowedForItsEntryIsNotInTheTable() {
        // 0x30 is the temperature's Celsius code: not one the speed display units may hold
        assertEquals(CockpitModel.NOT_IN_TABLE, screen(speedUnits to Reading.Int32(0x30)).speedUnits)
        assertEquals(CockpitModel.NOT_IN_TABLE, screen(tempUnits to Reading.Int32(0x91)).temperatureUnits)
    }

    @Test fun theFuelConsumptionUnitIsABoolean() {
        assertEquals(CockpitModel.DISTANCE_OVER_VOLUME, screen(consumption to Reading.Bool(true)).fuelConsumptionUnits)
        assertEquals(CockpitModel.VOLUME_OVER_DISTANCE, screen(consumption to Reading.Bool(false)).fuelConsumptionUnits)
        assertEquals(CockpitModel.NO_DATA, screen(consumption to Reading.Int32(1)).fuelConsumptionUnits)
    }

    // --- the telltale on for R6 ON only ------------------------------------------------------------------------

    @Test fun theTelltaleIsOnForOnOnly() {
        assertEquals(Telltale.ON, screen(hazard to Reading.Int32(VehicleLightState.ON)).hazard)
        assertEquals(Telltale.OFF, screen(hazard to Reading.Int32(VehicleLightState.OFF)).hazard)
        assertEquals(Telltale.OFF, screen(hazard to Reading.Int32(VehicleLightState.DAYTIME_RUNNING)).hazard)
        assertEquals(Telltale.NOT_IN_TABLE, screen(hazard to Reading.Int32(3)).hazard)
        assertEquals(Telltale.NO_DATA, screen(hazard to Reading.Unavailable).hazard)
        assertEquals(Telltale.NO_DATA, screen().hazard)
        assertEquals(Telltale.NO_DATA, screen(hazard to Reading.Bool(true)).hazard)
    }

    @Test fun theTelltaleIsLitForOnAndForNothingElse() {
        assertEquals(setOf(Telltale.ON), Telltale.entries.filter { it.lit }.toSet())
        assertTrue(screen(hazard to Reading.Int32(VehicleLightState.ON)).hazard.lit)
        for (r in listOf(Reading.Int32(VehicleLightState.OFF), Reading.Int32(3), Reading.Unavailable)) {
            assertFalse(r.toString(), screen(hazard to r).hazard.lit)
        }
        assertFalse(screen().hazard.lit)
    }

    // --- NO DATA for an unavailable or never-received property, never a default --------------------------------

    @Test fun nothingReceivedShowsNoDataEverywhere() {
        val s = screen()
        for (t in texts(s)) assertEquals(CockpitModel.NO_DATA, t)
        assertEquals(Telltale.NO_DATA, s.hazard)
    }

    @Test fun eachUnavailablePropertyShowsNoData() {
        val keys = listOf(speed, gearSel, gearCur) + CockpitTable.ENTRIES.map { PropKey(it.propId, it.area) }
        val s = CockpitModel.screen(
            keys.associateWith { Reading.Unavailable } + (hazard to Reading.Unavailable), Aosp.impl3,
        )
        for (t in texts(s)) assertEquals(CockpitModel.NO_DATA, t)
        assertEquals(Telltale.NO_DATA, s.hazard)
    }

    @Test fun aValueOfTheWrongKindShowsNoData() {
        val s = screen(
            speed to Reading.Int32(10), gearSel to Reading.Float32(1.0f), gearCur to Reading.Bool(true),
            tempUnits to Reading.Float32(48.0f), left to Reading.Int32(21),
        )
        assertEquals(CockpitModel.NO_DATA, s.speed)
        assertEquals(CockpitModel.NO_DATA, s.gearSelected)
        assertEquals(CockpitModel.NO_DATA, s.gearCurrent)
        assertEquals(CockpitModel.NO_DATA, s.temperatureUnits)
        assertEquals(CockpitModel.NO_DATA, s.temperatureRow1Left)
    }

    @Test fun oneUnavailablePropertyLeavesTheOthersShown() {
        val s = screen(speed to Reading.Unavailable, gearCur to Reading.Int32(VehicleGear.GEAR_3))
        assertEquals(CockpitModel.NO_DATA, s.speed)
        assertEquals("3", s.gearCurrent)
    }

    // --- the model's part: no timestamp, rate or count in what it shows -----------------------------------------

    @Test fun theScreenHoldsOnlyItsFields() {
        val fields = Screen::class.java.declaredFields.map { it.name }.filter { !it.startsWith("$") }.toSet()
        assertEquals(
            setOf(
                "speed", "gearSelected", "gearCurrent", "hazard", "temperatureUnits", "distanceUnits",
                "fuelVolumeUnits", "tirePressureUnits", "evBatteryUnits", "fuelConsumptionUnits", "speedUnits",
                "temperatureRow1Left", "temperatureRow1Right",
            ),
            fields,
        )
    }

    @Test fun theModelTakesNoClock() {
        val m = CockpitModel::class.java.declaredMethods.single { it.name == "screen" }
        assertEquals(listOf(Map::class.java, Map::class.java), m.parameterTypes.toList())
    }

    @Test fun everyTextIsAValueAUnitOrAMarker() {
        val unitNames = CockpitModel.UNIT_NAMES.values.map { Regex.escape(it) }
        val allowed = Regex(
            "NO DATA|NOT IN TABLE|[PRND1-9]|UNKNOWN|-?\\d+ (km/h|mph)|-?\\d+\\.\\d \u00B0[CF]|" +
                "distance/volume|volume/distance|" + unitNames.joinToString("|"),
        )
        val samples = listOf(
            screen(),
            screen(
                speed to Reading.Float32(27.7f), speedUnits to Reading.Int32(0x91), gearSel to Reading.Int32(8),
                gearCur to Reading.Int32(0x40), hazard to Reading.Int32(1), tempUnits to Reading.Int32(0x31),
                left to Reading.Float32(20.5f), right to Reading.Float32(30.0f), consumption to Reading.Bool(false),
            ),
        ) + CockpitTable.ENTRIES.filter { it.kind == Kind.ENUM }.flatMap { e ->
            e.allowed.map { screen(PropKey(e.propId, e.area) to Reading.Int32(it)) }
        }
        for (s in samples) for (t in texts(s)) assertTrue(t, allowed.matches(t))
    }
}
