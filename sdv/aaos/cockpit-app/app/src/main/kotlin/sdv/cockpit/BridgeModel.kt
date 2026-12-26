package sdv.cockpit

// The pure half of the AAOS bridge's beat: which of the bridge's rows are current. The VHAL holds a row's last value for
// ever and marks it available, so a speed looks the same after the Orin has stopped as before; only the beat tells the
// two apart. No Android import, no clock, no I/O, so the JVM tests on the PC hold all of it.

/** The beat's contract, equal to sdv/aaos/vhal_map.py's (tests/test_sdv_aaos_beat.py holds them equal): the action, the
 *  rows' key and its value, row names in order joined by dots or [NONE], and the key of the time up to which they are current,
 *  a long on the clock of SystemClock.elapsedRealtime, which a beat that names rows always has. */
object BridgeChannel {
    const val ACTION = "sdv.cockpit.action.BRIDGE"
    const val ROWS = "rows"
    const val UNTIL = "until"
    const val NONE = "none"
    val ROWS_RE = Regex("R[1-6](\\.R[1-6]){0,5}")
}

/** Whether the bridge's values are current: the speed and both gears (the hazard may never have had a value), some of
 *  the rows, or none, with the time since a beat last named one. */
enum class BridgeState { CURRENT, IN_PART, SILENT, NEVER }

data class BridgeLink(val state: BridgeState, val silentS: Long)

/** One accepted beat: the rows it names and the device's time since its boot, in ms, up to which they are current. */
data class Beat(val rows: Set<String>, val untilMs: Long)

object BridgeModel {
    /** Design value: how far ahead a beat's end may lie. The sink never says more than vhal_core.VALUE_MAX_S, so one further
     *  ahead is no beat of its. */
    const val AHEAD_MAX_MS = 1_800L

    /** Design value: how long a return to the main screen may show the speed's unit from before. */
    const val UNIT_HELD_MS = 5_000L

    /** The bridge's rows this app shows, by their names in the beat. */
    val SHOWN: Map<String, Int> = mapOf(
        "R2" to VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY,
        "R4" to VhalRows.R4_GEAR_SELECTION,
        "R5" to VhalRows.R5_CURRENT_GEAR,
        "R6" to VhalRows.R6_HAZARD_LIGHTS_STATE,
    )

    private val PERIODIC: Set<String> = SHOWN.keys - "R6"
    private val SPEED_UNIT = CockpitTable.entry("0x11400605").propId

    /** The beat of a broadcast that came at [nowMs], or null to refuse it (the last beat is kept, to its own end). A beat that
     *  names rows says until when, and one that names none needs not. One whose end has passed waited on the way, as from a
     *  shell that the bridge has left: the beat held, a newer one, goes on. */
    fun accept(rows: String?, untilMs: Long?, nowMs: Long): Beat? = when {
        rows == null -> null
        rows == BridgeChannel.NONE -> Beat(emptySet(), 0)
        !BridgeChannel.ROWS_RE.matches(rows) || untilMs == null || untilMs < nowMs || untilMs - nowMs > AHEAD_MAX_MS -> null
        else -> Beat(rows.split(".").toSet(), untilMs)
    }

    /** The rows that [beat] names, up to its end; none after it. */
    fun current(beat: Beat?, nowMs: Long): Set<String> = if (beat != null && nowMs <= beat.untilMs) beat.rows else emptySet()

    /** [readings] without each of the bridge's rows that are not current by [beat], so that the screen shows NO DATA for
     *  it. Every other reading stays: its value is the car's own. */
    fun live(readings: Map<PropKey, Reading>, beat: Beat?, nowMs: Long): Map<PropKey, Reading> {
        val old = SHOWN.filterKeys { it !in current(beat, nowMs) }.values
        return readings.filterKeys { it.propId !in old }
    }

    /** [readings], and what is not read again yet as it was when the screen was left at [leftMs]: a return shows no NO DATA
     *  while CarService connects. The bridge's rows are so held only to the end of [left], the beat of that time: a later one
     *  speaks of later values. The speed's unit, the car's own, is held for [UNIT_HELD_MS]. What is read now, unavailable
     *  too, always goes before. */
    fun returned(readings: Map<PropKey, Reading>, before: Map<PropKey, Reading>, left: Beat?, leftMs: Long, nowMs: Long): Map<PropKey, Reading> {
        val rows = current(left, nowMs).mapNotNull { SHOWN[it] }
        val unit = nowMs - leftMs in 0..UNIT_HELD_MS
        return before.filterKeys { it.propId in rows || (unit && it.propId == SPEED_UNIT) } + readings
    }

    /** The links page's line for the last beat; [namedMs] is the time since one last named a row, null with none yet. */
    fun link(beat: Beat?, nowMs: Long, namedMs: Long?): BridgeLink {
        val rows = current(beat, nowMs)
        return when {
            beat == null || namedMs == null || namedMs < 0 -> BridgeLink(BridgeState.NEVER, 0)
            rows.isEmpty() -> BridgeLink(BridgeState.SILENT, namedMs / 1000)
            rows.containsAll(PERIODIC) -> BridgeLink(BridgeState.CURRENT, 0)
            else -> BridgeLink(BridgeState.IN_PART, 0)
        }
    }
}
