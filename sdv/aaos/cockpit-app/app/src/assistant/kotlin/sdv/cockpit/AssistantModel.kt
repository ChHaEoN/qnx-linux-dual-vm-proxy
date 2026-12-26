package sdv.cockpit

import java.util.Locale
import sdv.cockpit.assistant.Answer
import sdv.cockpit.assistant.Command

// From the assistant's proposal to the write model's question: a cockpit table key and a value. No Android import, no
// clock, no I/O. Nothing here decides what may be written: every way ends in WriteModel.

/** What the screen asks the user to confirm: a key of the cockpit table and the value asked for. */
data class Pending(val key: String, val value: Reading)

/** What a proposal comes to: something to confirm, or the write model's refusal. */
sealed class Offer {
    data class Confirm(val pending: Pending) : Offer()
    data class Refused(val why: Refusal) : Offer()
}

object AssistantModel {
    private const val LEFT = "0x15600503:0x1"
    private const val RIGHT = "0x15600503:0x4"

    /** Each command that sets a display unit, with its key and the value it asks for. The speed unit's is in the table
     *  as report only, so WriteModel refuses it. */
    val UNITS: Map<Command, Pending> = mapOf(
        Command.TEMP_UNIT_C to Pending("0x1140050e", Reading.Int32(0x30)),
        Command.TEMP_UNIT_F to Pending("0x1140050e", Reading.Int32(0x31)),
        Command.DISTANCE_KM to Pending("0x11400600", Reading.Int32(0x23)),
        Command.DISTANCE_MI to Pending("0x11400600", Reading.Int32(0x24)),
        Command.FUEL_L to Pending("0x11400601", Reading.Int32(0x41)),
        Command.FUEL_GAL to Pending("0x11400601", Reading.Int32(0x42)),
        Command.TIRE_KPA to Pending("0x11400602", Reading.Int32(0x70)),
        Command.TIRE_PSI to Pending("0x11400602", Reading.Int32(0x71)),
        Command.TIRE_BAR to Pending("0x11400602", Reading.Int32(0x72)),
        Command.EV_WH to Pending("0x11400603", Reading.Int32(0x60)),
        Command.EV_AH to Pending("0x11400603", Reading.Int32(0x64)),
        Command.EV_KWH to Pending("0x11400603", Reading.Int32(0x65)),
        Command.CONSUMPTION_DIST_VOL to Pending("0x11200604", Reading.Bool(true)),
        Command.CONSUMPTION_VOL_DIST to Pending("0x11200604", Reading.Bool(false)),
        Command.SPEED_UNIT to Pending("0x11400605", Reading.Int32(0x91)),
    )

    /** What [p] comes to with the values read back and the car's grids, by WriteModel's plan() or step(). */
    fun offer(p: Answer.Proposal, readings: Map<PropKey, Reading>, grids: Map<Int, TempGrid>): Offer = when (p.command) {
        Command.LEFT_UP -> step(LEFT, 1, readings, grids)
        Command.LEFT_DOWN -> step(LEFT, -1, readings, grids)
        Command.RIGHT_UP -> step(RIGHT, 1, readings, grids)
        Command.RIGHT_DOWN -> step(RIGHT, -1, readings, grids)
        Command.LEFT_SET -> value(LEFT, p.celsius, grids)
        Command.RIGHT_SET -> value(RIGHT, p.celsius, grids)
        else -> UNITS.getValue(p.command).let { toOffer(it.key, WriteModel.plan(it.key, it.value, grids)) }
    }

    /** The write for a confirmed [p], judged again with the grids as they are now. */
    fun confirmed(p: Pending, grids: Map<Int, TempGrid>): WriteResult = WriteModel.plan(p.key, p.value, grids)

    /** The value as the confirmation shows it: a unit's name, or the set point in Celsius whatever the display unit. */
    fun valueText(p: Pending): String = when (val v = p.value) {
        is Reading.Float32 -> String.format(Locale.ROOT, "%.1f \u00B0C", v.value)
        else -> CockpitModel.unitText(CockpitTable.entry(p.key), v)
    }

    private fun step(key: String, steps: Int, readings: Map<PropKey, Reading>, grids: Map<Int, TempGrid>): Offer {
        val e = CockpitTable.entry(key)
        return toOffer(key, WriteModel.step(key, readings[PropKey(e.propId, e.area)], steps, grids))
    }

    private fun value(key: String, celsius: Float?, grids: Map<Int, TempGrid>): Offer {
        if (celsius == null) return Offer.Refused(Refusal.NO_VALUE)
        return toOffer(key, WriteModel.plan(key, Reading.Float32(celsius), grids))
    }

    private fun toOffer(key: String, r: WriteResult): Offer = when (r) {
        is WriteResult.Set -> Offer.Confirm(Pending(key, r.value))
        is WriteResult.Refused -> Offer.Refused(r.why)
    }
}
