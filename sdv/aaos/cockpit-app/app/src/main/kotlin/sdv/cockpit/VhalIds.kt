package sdv.cockpit

// The VHAL ids and codes the app reads, and those it never writes, copied from sdv/aaos/vhal_map.py (ROWS, ENUMS,
// NOT_WRITTEN) and sdv/aaos/cockpit_table.py (ENTRIES). tests/test_sdv_aaos_app.py reads this file as text and holds
// every value to those sources (the speed units' id through the test's own MANAGER_ID), so each constant keeps the
// one-line form it reads: `const val NAME = number` and one `Entry(...)` per line. The temperature grid is not copied:
// the app takes it from the VHAL's config (TempGrid). Pure Kotlin: nothing here imports Android.

/** The bridge's six rows, `R<n>_<property> = id`. The app reads R2, R4, R5 and R6; R1 and R3 stand for the check. */
object VhalRows {
    const val R1_PERF_VEHICLE_SPEED = 0x11600207
    const val R2_PERF_VEHICLE_SPEED_DISPLAY = 0x11600208
    const val R3_PERF_STEERING_ANGLE = 0x11600209
    const val R4_GEAR_SELECTION = 0x11400400
    const val R5_CURRENT_GEAR = 0x11400401
    const val R6_HAZARD_LIGHTS_STATE = 0x11400e03
}

/** The properties vhal_map.py never writes, by their AOSP names: WriteModel refuses them, as it refuses R1-R6. */
object NotWritten {
    const val TURN_SIGNAL_STATE = 0x11400408
    const val TURN_SIGNAL_LIGHT_STATE = 0x11400410
    const val TURN_SIGNAL_SWITCH = 0x11400411
    const val PARKING_BRAKE_ON = 0x11200402
    const val IGNITION_STATE = 0x11400409
    const val PERF_REAR_STEERING_ANGLE = 0x11600210
}

/** VehicleGear, the codes R4 and R5 hold. */
object VehicleGear {
    const val GEAR_UNKNOWN = 0x0
    const val GEAR_NEUTRAL = 0x1
    const val GEAR_REVERSE = 0x2
    const val GEAR_PARK = 0x4
    const val GEAR_DRIVE = 0x8
    const val GEAR_1 = 0x10
    const val GEAR_2 = 0x20
    const val GEAR_3 = 0x40
    const val GEAR_4 = 0x80
    const val GEAR_5 = 0x100
    const val GEAR_6 = 0x200
    const val GEAR_7 = 0x400
    const val GEAR_8 = 0x800
    const val GEAR_9 = 0x1000
}

/** VehicleLightState, the codes R6 holds. */
object VehicleLightState {
    const val OFF = 0
    const val ON = 1
    const val DAYTIME_RUNNING = 2
}

/** An entry's kind: an enum code, a boolean, or a temperature in Celsius. */
enum class Kind { ENUM, BOOL, TEMP }

/** One cockpit setting: its key (`0x%08x`, or `0x%08x:0x%x` for an area), id (the one CarPropertyManager takes, the
 *  key's id but for the speed units), area (0 for a global), kind, the codes it may hold (an enum's configArray, in its
 *  order; empty for the others) and whether it is settable (WriteModel writes only the settable ones). */
class Entry(
    val key: String,
    val propId: Int,
    val area: Int,
    val kind: Kind,
    val allowed: IntArray,
    val settable: Boolean,
)

/** The cockpit table: seven display units and HVAC_TEMPERATURE_SET in five areas, in the table's order. */
object CockpitTable {
    val ENTRIES: List<Entry> = listOf(
        Entry("0x1140050e", 0x1140050e, 0x0, Kind.ENUM, intArrayOf(0x31, 0x30), true),
        Entry("0x11400600", 0x11400600, 0x0, Kind.ENUM, intArrayOf(0x23, 0x24), true),
        Entry("0x11400601", 0x11400601, 0x0, Kind.ENUM, intArrayOf(0x41, 0x42), true),
        Entry("0x11400602", 0x11400602, 0x0, Kind.ENUM, intArrayOf(0x70, 0x71, 0x72), true),
        Entry("0x11400603", 0x11400603, 0x0, Kind.ENUM, intArrayOf(0x60, 0x64, 0x65), true),
        Entry("0x11200604", 0x11200604, 0x0, Kind.BOOL, intArrayOf(), true),
        // Codes: mph and km/h; the table's m/s is left out, as a speed is shown in no other unit than these two.
        // Key: the table's, the HAL's id as `cmd car_service` reads it. Id: CarPropertyManager's, the SDK's constant.
        Entry("0x11400605", 0x11400604, 0x0, Kind.ENUM, intArrayOf(0x90, 0x91), false),
        Entry("0x15600503:0x1", 0x15600503, 0x1, Kind.TEMP, intArrayOf(), true),
        Entry("0x15600503:0x4", 0x15600503, 0x4, Kind.TEMP, intArrayOf(), true),
        Entry("0x15600503:0x10", 0x15600503, 0x10, Kind.TEMP, intArrayOf(), false),
        Entry("0x15600503:0x40", 0x15600503, 0x40, Kind.TEMP, intArrayOf(), false),
        Entry("0x15600503:0x20", 0x15600503, 0x20, Kind.TEMP, intArrayOf(), false),
    )
    val BY_KEY: Map<String, Entry> = ENTRIES.associateBy { it.key }

    fun entry(key: String): Entry = BY_KEY[key] ?: throw IllegalArgumentException("no entry $key")
}
