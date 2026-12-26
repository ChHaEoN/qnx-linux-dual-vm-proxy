package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import sdv.cockpit.assistant.Answer
import sdv.cockpit.assistant.Command
import sdv.cockpit.assistant.Interpreter

class AssistantModelTest {
    private val left = CockpitTable.entry("0x15600503:0x1")
    private val right = CockpitTable.entry("0x15600503:0x4")
    private val grid = TempGrid.of(listOf(160, 280, 5))!!
    private val grids = mapOf(left.area to grid, right.area to grid)
    private val readings = mapOf<PropKey, Reading>(
        PropKey(left.propId, left.area) to Reading.Float32(21.0f),
        PropKey(right.propId, right.area) to Reading.Float32(28.0f),
    )

    private fun offer(c: Command, celsius: Float? = null, r: Map<PropKey, Reading> = readings, g: Map<Int, TempGrid> = grids) =
        AssistantModel.offer(Answer.Proposal(c, celsius), r, g)

    private fun confirm(key: String, celsius: Float) = Offer.Confirm(Pending(key, Reading.Float32(celsius)))

    @Test
    fun eachUnitCommandAsksForTheUnitItsNameSays() {
        val want = mapOf(
            Command.TEMP_UNIT_C to "\u00B0C", Command.TEMP_UNIT_F to "\u00B0F",
            Command.DISTANCE_KM to "km", Command.DISTANCE_MI to "mi",
            Command.FUEL_L to "L", Command.FUEL_GAL to "US gal",
            Command.TIRE_KPA to "kPa", Command.TIRE_PSI to "psi", Command.TIRE_BAR to "bar",
            Command.EV_WH to "Wh", Command.EV_AH to "Ah", Command.EV_KWH to "kWh",
            Command.CONSUMPTION_DIST_VOL to "distance/volume", Command.CONSUMPTION_VOL_DIST to "volume/distance",
        )
        for ((c, text) in want) {
            val o = offer(c)
            assertTrue("$c", o is Offer.Confirm)
            assertEquals(text, AssistantModel.valueText((o as Offer.Confirm).pending))
        }
        val setPoints = Command.entries.filter { it.name.startsWith("LEFT_") || it.name.startsWith("RIGHT_") }
        assertEquals(Command.entries.toSet(), want.keys + setPoints + Command.SPEED_UNIT)
    }

    @Test
    fun theUnitCommandsReachEveryValueOfEverySettableUnitAndNoOther() {
        val asked = AssistantModel.UNITS.values.filter { it.key != "0x11400605" }.toSet()
        val offered = WriteModel.SETTABLE.flatMap { e -> WriteModel.choices(e).map { Pending(e.key, it) } }.toSet()
        assertEquals(offered, asked)
    }

    @Test
    fun theSpeedUnitIsRefusedByTheTable() {
        assertEquals(Offer.Refused(Refusal.NOT_SETTABLE), offer(Command.SPEED_UNIT))
    }

    @Test
    fun aStepMovesItsOwnSideByOneStepAndIsRefusedPastTheEnd() {
        assertEquals(confirm(left.key, 21.5f), offer(Command.LEFT_UP))
        assertEquals(confirm(left.key, 20.5f), offer(Command.LEFT_DOWN))
        assertEquals(confirm(right.key, 27.5f), offer(Command.RIGHT_DOWN))
        assertEquals(Offer.Refused(Refusal.OFF_GRID), offer(Command.RIGHT_UP))
        assertEquals(Offer.Refused(Refusal.NO_VALUE), offer(Command.LEFT_UP, r = emptyMap()))
    }

    @Test
    fun aValueGoesToItsOwnSideOnTheGridOrIsRefused() {
        assertEquals(confirm(left.key, 22.5f), offer(Command.LEFT_SET, 22.5f))
        assertEquals(confirm(right.key, 19.0f), offer(Command.RIGHT_SET, 19.0f))
        assertEquals("19.0 \u00B0C", AssistantModel.valueText(Pending(right.key, Reading.Float32(19.0f))))
        for (off in listOf(21.3f, 70.0f, 15.5f)) assertEquals(Offer.Refused(Refusal.OFF_GRID), offer(Command.LEFT_SET, off))
        assertEquals(Offer.Refused(Refusal.NO_VALUE), offer(Command.LEFT_SET, null))
        assertEquals(Offer.Refused(Refusal.NO_RANGE), offer(Command.LEFT_SET, 21.0f, g = emptyMap()))
    }

    @Test
    fun aConfirmedValueIsJudgedAgain() {
        val p = Pending(left.key, Reading.Float32(27.0f))
        assertEquals(WriteResult.Set(left.propId, left.area, p.value), AssistantModel.confirmed(p, grids))
        assertEquals(WriteResult.Refused(Refusal.NO_RANGE), AssistantModel.confirmed(p, emptyMap()))
        val narrower = mapOf(left.area to TempGrid.of(listOf(160, 260, 5))!!)
        assertEquals(WriteResult.Refused(Refusal.OFF_GRID), AssistantModel.confirmed(p, narrower))
    }

    /** The screen's way from a sentence to its Confirm button: one that is not understood leaves nothing to confirm, and takes
     *  the proposal before it away. */
    @Test
    fun aSentenceThatIsNotUnderstoodLeavesNothingToConfirm() {
        val s = AssistantState().also { it.loaded(true) }
        fun ask(text: String) {
            val answer = Interpreter.judge(Command.LEFT_UP, text) as? Answer.Proposal
            assertTrue(s.answered(s.asked(), answer?.let { AssistantModel.offer(it, readings, grids) }))
        }
        for (text in listOf("left not warmer", "plus chaud \u00E0 gauche", "")) {
            ask("left warmer")
            val before = s.shown!!
            assertEquals(confirm(left.key, 21.5f), Offer.Confirm(before))
            assertTrue(s.canConfirm)
            ask(text)
            assertNull(text, s.shown)
            assertFalse(text, s.canConfirm)
            assertNull(text, s.confirm(before))
        }
    }

    @Test
    fun noCommandReachesAForbiddenProperty() {
        val offers = Command.entries.map { offer(it, if (it.takesNumber) 20.0f else null) }
        val keys = offers.filterIsInstance<Offer.Confirm>().map { it.pending.key }
        assertTrue(keys.isNotEmpty())
        for (k in keys) assertFalse(k, CockpitTable.entry(k).propId in WriteModel.FORBIDDEN)
    }
}
