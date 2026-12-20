package sdv.cockpit

// The pure half of the settings write: a key and a value in, the property, area and value to set out, or a refusal.
// No Android import, no clock, no I/O, so the JVM tests on the PC hold all of it. CarWriter sets only what plan() or
// step() returns; SettingsActivity asks for one only on a tap.

/** Why no write is made. */
enum class Refusal {
    /** One of the bridge's rows R1-R6 or a property in vhal_map.py's NOT_WRITTEN: refused whatever a table says. */
    FORBIDDEN,
    /** Not a settable entry of the cockpit table: report only (the speed units, the row-2 set points) or not in it. */
    NOT_SETTABLE,
    /** A value of another kind than the entry's: an enum takes an Int32, the bool a Bool, a set point a Float32. */
    WRONG_KIND,
    /** An enum code the entry does not allow. */
    NOT_ALLOWED,
    /** A set point that is NaN or an infinity. */
    NOT_FINITE,
    /** A set point off its area's grid; it is never rounded onto it. */
    OFF_GRID,
    /** A step from a set point that has not been read. */
    NO_VALUE,
    /** A set point whose area has no grid from the VHAL's config: not read yet, or not of the form (the app never
     *  falls back to a grid of its own). */
    NO_RANGE,
}

/** What the model decides: the one write to make, or why none is made. */
sealed class WriteResult {
    data class Set(val propId: Int, val area: Int, val value: Reading) : WriteResult()
    data class Refused(val why: Refusal) : WriteResult()
}

object WriteModel {
    /** Never written, whatever a table says: the bridge's six rows and vhal_map.py's NOT_WRITTEN. */
    val FORBIDDEN: Set<Int> = setOf(
        VhalRows.R1_PERF_VEHICLE_SPEED,
        VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY,
        VhalRows.R3_PERF_STEERING_ANGLE,
        VhalRows.R4_GEAR_SELECTION,
        VhalRows.R5_CURRENT_GEAR,
        VhalRows.R6_HAZARD_LIGHTS_STATE,
        NotWritten.TURN_SIGNAL_STATE,
        NotWritten.TURN_SIGNAL_LIGHT_STATE,
        NotWritten.TURN_SIGNAL_SWITCH,
        NotWritten.PARKING_BRAKE_ON,
        NotWritten.IGNITION_STATE,
        NotWritten.PERF_REAR_STEERING_ANGLE,
    )

    /** The entries a table lets the app write: its settable ones, never a forbidden id. */
    fun settable(entries: List<Entry>): List<Entry> = entries.filter { it.settable && it.propId !in FORBIDDEN }

    /** The cockpit table's settable entries, in its order: the rows of the settings screen. */
    val SETTABLE: List<Entry> = settable(CockpitTable.ENTRIES)

    /**
     * The write for [key] (the table's key form) and [value], or why there is none: a key the table does not hold or
     * marks report only, a forbidden id, a value of another kind than the entry's, an enum code the entry does not
     * allow, a set point whose area has no grid in [grids] (each row-1 area's, from HVAC_TEMPERATURE_SET's config),
     * that is not finite or that is off its area's grid. The value is passed on as it came, never rounded. [entries] is
     * the cockpit table; a test may pass another.
     */
    fun plan(
        key: String,
        value: Reading,
        grids: Map<Int, TempGrid>,
        entries: List<Entry> = CockpitTable.ENTRIES,
    ): WriteResult {
        val e = entries.firstOrNull { it.key == key } ?: return WriteResult.Refused(Refusal.NOT_SETTABLE)
        if (e.propId in FORBIDDEN) return WriteResult.Refused(Refusal.FORBIDDEN)
        if (!e.settable) return WriteResult.Refused(Refusal.NOT_SETTABLE)
        val why: Refusal? = when (e.kind) {
            Kind.ENUM -> when {
                value !is Reading.Int32 -> Refusal.WRONG_KIND
                value.value !in e.allowed -> Refusal.NOT_ALLOWED
                else -> null
            }
            Kind.BOOL -> if (value is Reading.Bool) null else Refusal.WRONG_KIND
            Kind.TEMP -> {
                val grid = grids[e.area]
                when {
                    value !is Reading.Float32 -> Refusal.WRONG_KIND
                    grid == null -> Refusal.NO_RANGE
                    value.value.isNaN() || value.value.isInfinite() -> Refusal.NOT_FINITE
                    !grid.onGrid(value.value) -> Refusal.OFF_GRID
                    else -> null
                }
            }
        }
        return if (why == null) WriteResult.Set(e.propId, e.area, value) else WriteResult.Refused(why)
    }

    /**
     * The write for a set point button: [current], the set point as read back, moved by [steps] steps of its area's
     * grid in [grids] (in Celsius, whatever the display unit), then planned as any other value, so a step past either
     * end of the grid, or from a value off it, is refused and never rounded. Refused NO_RANGE when the area has no
     * grid, then NO_VALUE when [current] is not a read set point.
     */
    fun step(key: String, current: Reading?, steps: Int, grids: Map<Int, TempGrid>): WriteResult {
        val e = CockpitTable.BY_KEY[key]
        if (e == null || e.propId in FORBIDDEN || !e.settable) return plan(key, Reading.Unavailable, grids)
        if (e.kind != Kind.TEMP) return WriteResult.Refused(Refusal.WRONG_KIND)
        val grid = grids[e.area] ?: return WriteResult.Refused(Refusal.NO_RANGE)
        if (current !is Reading.Float32) return WriteResult.Refused(Refusal.NO_VALUE)
        val t = grid.tenths(current.value) ?: return plan(key, current, grids)
        val next = t.toLong() + steps.toLong() * grid.step
        return plan(key, Reading.Float32((next / 10.0).toFloat()), grids)
    }

    /** The values the settings screen offers for an entry: an enum's allowed codes in the table's order, both values
     *  of the bool, none for a set point (it has the step buttons). */
    fun choices(e: Entry): List<Reading> = when (e.kind) {
        Kind.ENUM -> e.allowed.map { Reading.Int32(it) }
        Kind.BOOL -> listOf(Reading.Bool(true), Reading.Bool(false))
        Kind.TEMP -> emptyList()
    }
}
