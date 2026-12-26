package sdv.cockpit

import java.util.Locale

// The pure half of the app: property values in, display text out. No Android import, no clock, no I/O, so the JVM
// tests on the PC hold all of it. CarReader feeds it; MainActivity shows what it returns.

/** A property in one area (0 for a global). */
data class PropKey(val propId: Int, val area: Int)

/** A property's last reading as CarReader got it: a value of one kind, or unavailable. A property with no reading at
 *  all is simply absent from the map. */
sealed class Reading {
    data class Int32(val value: Int) : Reading()
    data class Float32(val value: Float) : Reading()
    data class Bool(val value: Boolean) : Reading()
    object Unavailable : Reading()
}

/** One area's limits as HVAC_TEMPERATURE_SET's config gives them: min and max in Celsius, null where it gives none. */
data class AreaLimits(val min: Float?, val max: Float?) {
    companion object {
        /** The limits from the config's values as the SDK hands them: a value present but not a Float is taken as NaN
         *  (so the area's limits disagree with any grid), never as absent. */
        fun of(min: Any?, max: Any?): AreaLimits = AreaLimits(limit(min), limit(max))

        private fun limit(v: Any?): Float? = if (v == null) null else v as? Float ?: Float.NaN
    }
}

/**
 * The vehicle's HVAC_TEMPERATURE_SET grid in tenths of a degree Celsius: lo, hi and step from the property's
 * configArray, with the vehicle's own Fahrenheit point for each step where the array has a second triple (the rule sdv/aaos/vhal_conformance.py's vehicle_grid, area_grid and grid_tenths hold for the
 * check). Made only by [of] and [forArea], so every grid is well formed. The app holds no grid of its own: with
 * none from the config a set point shows NOT IN TABLE and a tap on it is refused (WriteModel's NO_RANGE).
 */
class TempGrid private constructor(val lo: Int, val hi: Int, val step: Int, private val fahrenheit: Triple<Int, Int, Int>?) {

    /** G4: the grid point t (lo <= t <= hi, t - lo a multiple of step) whose t / 10 is [celsius] as binary32, else
     *  null; never rounded to the grid. */
    fun tenths(celsius: Float): Int? {
        if (celsius.isNaN() || celsius.isInfinite()) return null
        val near = Math.floor(celsius.toDouble() * 10)
        if (near < lo - 2.0 || near > hi + 2.0) return null
        val n = near.toLong()
        for (t in n - 1..n + 2) {
            if (t >= lo && t <= hi && (t - lo) % step == 0L && same32(t, celsius)) return t.toInt()
        }
        return null
    }

    /** Whether [celsius] is on the grid (G4). */
    fun onGrid(celsius: Float): Boolean = tenths(celsius) != null

    /** The vehicle's Fahrenheit point, in tenths, for the grid point [celsius]: the one at the same step index, as
     *  HVAC_TEMPERATURE_SET's reference asks where there is a configArray, never 9 / 5 + 32. Null off the grid, with no
     *  Fahrenheit triple, and past that triple's end. */
    fun fahrenheitTenths(celsius: Float): Int? {
        val t = tenths(celsius) ?: return null
        val (fLo, fHi, fStep) = fahrenheit ?: return null
        val f = fLo + (t.toLong() - lo) / step * fStep
        return if (f <= fHi) f.toInt() else null
    }

    override fun toString(): String = "TempGrid($lo, $hi, $step)"

    companion object {
        /** G1 and G2: 3 or 6 ints, each triple with step > 0, lo < hi and hi - lo a multiple of step; the grid is the
         *  first (Celsius) triple, the second gives the same steps' Fahrenheit points. Null else. */
        fun of(configArray: List<Int>?): TempGrid? {
            if (configArray == null || configArray.size !in listOf(3, 6)) return null
            if (!configArray.chunked(3).all { (lo, hi, step) -> wellFormed(lo, hi, step) }) return null
            val f = if (configArray.size == 6) Triple(configArray[3], configArray[4], configArray[5]) else null
            return TempGrid(configArray[0], configArray[1], configArray[2], f)
        }

        /** G3: an area's grid. [limits] null (the config does not list the area), both null or both 0.0 (no limits)
         *  takes the configArray's triple; limits that are not the grid's ends as binary32, or only one of them,
         *  give none. */
        fun forArea(configArray: List<Int>?, limits: AreaLimits?): TempGrid? {
            val grid = of(configArray) ?: return null
            if (limits == null) return grid
            val (min, max) = limits
            if (min == null && max == null) return grid
            if (min == null || max == null) return null
            if (min == 0.0f && max == 0.0f) return grid
            return if (same32(grid.lo.toLong(), min) && same32(grid.hi.toLong(), max)) grid else null
        }

        /** Each of [areas] with its grid (G1-G3) from the configArray and the areas' [limits] (an area the config does
         *  not list is absent from them); an area with no grid is left out. */
        fun byArea(configArray: List<Int>?, limits: Map<Int, AreaLimits>, areas: IntArray): Map<Int, TempGrid> =
            areas.toList().mapNotNull { a -> forArea(configArray, limits[a])?.let { a to it } }.toMap()

        private fun wellFormed(lo: Int, hi: Int, step: Int): Boolean =
            step > 0 && lo < hi && (hi.toLong() - lo) % step == 0L

        /** t / 10 and v are one binary32 (by their bits, so 0.0 and -0.0 differ). */
        private fun same32(t: Long, v: Float): Boolean =
            (t / 10.0).toFloat().toRawBits() == v.toRawBits()
    }
}

/** The hazard telltale's state. */
enum class Telltale {
    ON, OFF, NO_DATA, NOT_IN_TABLE;

    /** Whether the telltale is lit: for ON only, never for OFF, NO DATA or NOT IN TABLE. */
    val lit: Boolean get() = this == ON
}

/** What the screen shows: each field a value with its unit, a gear label, a unit's name, NO DATA or NOT IN TABLE. */
data class Screen(
    val speed: String,
    val gearSelected: String,
    val gearCurrent: String,
    val hazard: Telltale,
    val temperatureUnits: String,
    val distanceUnits: String,
    val fuelVolumeUnits: String,
    val tirePressureUnits: String,
    val evBatteryUnits: String,
    val fuelConsumptionUnits: String,
    val speedUnits: String,
    val temperatureRow1Left: String,
    val temperatureRow1Right: String,
)

object CockpitModel {
    /** In place of any value whose property is unavailable or was never received: never a default value. */
    const val NO_DATA = "NO DATA"

    /** In place of a value the table (or VehicleGear, VehicleLightState) does not allow. */
    const val NOT_IN_TABLE = "NOT IN TABLE"

    const val DISTANCE_OVER_VOLUME = "distance/volume"
    const val VOLUME_OVER_DISTANCE = "volume/distance"

    private const val CELSIUS = "\u00B0C"
    private const val FAHRENHEIT = "\u00B0F"

    /** One label per VehicleGear code. */
    val GEAR_LABELS: Map<Int, String> = mapOf(
        VehicleGear.GEAR_UNKNOWN to "UNKNOWN",
        VehicleGear.GEAR_NEUTRAL to "N",
        VehicleGear.GEAR_REVERSE to "R",
        VehicleGear.GEAR_PARK to "P",
        VehicleGear.GEAR_DRIVE to "D",
        VehicleGear.GEAR_1 to "1",
        VehicleGear.GEAR_2 to "2",
        VehicleGear.GEAR_3 to "3",
        VehicleGear.GEAR_4 to "4",
        VehicleGear.GEAR_5 to "5",
        VehicleGear.GEAR_6 to "6",
        VehicleGear.GEAR_7 to "7",
        VehicleGear.GEAR_8 to "8",
        VehicleGear.GEAR_9 to "9",
    )

    /** The name of each unit code the app shows, after the SDK's android.car.VehicleUnit constants. */
    val UNIT_NAMES: Map<Int, String> = mapOf(
        0x90 to "mph",
        0x91 to "km/h",
        0x30 to CELSIUS,
        0x31 to FAHRENHEIT,
        0x23 to "km",
        0x24 to "mi",
        0x41 to "L",
        0x42 to "US gal",
        0x70 to "kPa",
        0x71 to "psi",
        0x72 to "bar",
        0x60 to "Wh",
        0x64 to "Ah",
        0x65 to "kWh",
    )

    private const val UNIT_MPS = 0x01
    private const val UNIT_MPH = 0x90
    private const val UNIT_KMH = 0x91
    private const val UNIT_FAHRENHEIT = 0x31

    private val TEMP_UNITS = CockpitTable.entry("0x1140050e")
    private val DISTANCE_UNITS = CockpitTable.entry("0x11400600")
    private val FUEL_VOLUME_UNITS = CockpitTable.entry("0x11400601")
    private val TIRE_PRESSURE_UNITS = CockpitTable.entry("0x11400602")
    private val EV_BATTERY_UNITS = CockpitTable.entry("0x11400603")
    private val FUEL_CONSUMPTION = CockpitTable.entry("0x11200604")
    private val SPEED_UNITS = CockpitTable.entry("0x11400605")
    private val ROW1_LEFT = CockpitTable.entry("0x15600503:0x1")
    private val ROW1_RIGHT = CockpitTable.entry("0x15600503:0x4")

    /**
     * The screen for these readings. [grids] holds each row-1 area's grid from HVAC_TEMPERATURE_SET's config; an area
     * absent from it shows its set point NOT IN TABLE.
     */
    fun screen(readings: Map<PropKey, Reading>, grids: Map<Int, TempGrid>): Screen {
        fun at(e: Entry): Reading? = readings[PropKey(e.propId, e.area)]
        val speedCode = allowedCode(SPEED_UNITS, at(SPEED_UNITS))
        val tempCode = allowedCode(TEMP_UNITS, at(TEMP_UNITS))
        return Screen(
            speed = speedText(readings[PropKey(VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, 0)], speedCode),
            gearSelected = gearText(readings[PropKey(VhalRows.R4_GEAR_SELECTION, 0)]),
            gearCurrent = gearText(readings[PropKey(VhalRows.R5_CURRENT_GEAR, 0)]),
            hazard = telltale(readings[PropKey(VhalRows.R6_HAZARD_LIGHTS_STATE, 0)]),
            temperatureUnits = unitText(TEMP_UNITS, at(TEMP_UNITS)),
            distanceUnits = unitText(DISTANCE_UNITS, at(DISTANCE_UNITS)),
            fuelVolumeUnits = unitText(FUEL_VOLUME_UNITS, at(FUEL_VOLUME_UNITS)),
            tirePressureUnits = unitText(TIRE_PRESSURE_UNITS, at(TIRE_PRESSURE_UNITS)),
            evBatteryUnits = unitText(EV_BATTERY_UNITS, at(EV_BATTERY_UNITS)),
            fuelConsumptionUnits = unitText(FUEL_CONSUMPTION, at(FUEL_CONSUMPTION)),
            speedUnits = speedUnitText(at(SPEED_UNITS)),
            temperatureRow1Left = temperatureText(at(ROW1_LEFT), tempCode, grids[ROW1_LEFT.area]),
            temperatureRow1Right = temperatureText(at(ROW1_RIGHT), tempCode, grids[ROW1_RIGHT.area]),
        )
    }

    /** A display-unit entry's text: the unit's name, NO DATA, or NOT IN TABLE for a code the entry does not allow. */
    fun unitText(e: Entry, r: Reading?): String = when (e.kind) {
        Kind.BOOL -> when (r) {
            is Reading.Bool -> if (r.value) DISTANCE_OVER_VOLUME else VOLUME_OVER_DISTANCE
            else -> NO_DATA
        }
        Kind.ENUM -> when (r) {
            is Reading.Int32 -> if (r.value in e.allowed) UNIT_NAMES[r.value] ?: NOT_IN_TABLE else NOT_IN_TABLE
            else -> NO_DATA
        }
        Kind.TEMP -> throw IllegalArgumentException("not a unit entry: ${e.key}")
    }

    /** The code a unit entry reads when it is one the entry allows, else null (a temperature is then shown in Celsius,
     *  the speed in km/h). */
    private fun allowedCode(e: Entry, r: Reading?): Int? =
        if (r is Reading.Int32 && r.value in e.allowed) r.value else null

    /** The display unit's code the car reads for a speed, null when it reads none the table allows. */
    fun speedUnit(readings: Map<PropKey, Reading>): Int? =
        allowedCode(SPEED_UNITS, readings[PropKey(SPEED_UNITS.propId, SPEED_UNITS.area)])

    /** A speed limit sent in km/h, in the car's unit and rounded down, so the text never allows more than the limit.
     *  In mph where the car reads that, else in km/h. Whole numbers only: a mile is 1.609344 km. */
    fun limitText(kmh: Int, unit: Int?): String = when (unit) {
        UNIT_MPH -> "${kmh * 1_000_000L / 1_609_344L} mph"
        else -> "$kmh km/h"
    }

    /** The unit the speed is shown in; a car that holds m/s has it shown in km/h. */
    private fun speedUnitText(r: Reading?): String =
        unitText(SPEED_UNITS, if (r is Reading.Int32 && r.value == UNIT_MPS) Reading.Int32(UNIT_KMH) else r)

    /** Design value: how long a screen that writes stays open while the car's state is not known, for CarService to
     *  connect and say it. Nothing is written meanwhile ([mayWrite]). */
    const val UNKNOWN_MAX_MS = 3_000L

    /** What the car says of its restrictions, [said], as this app takes it: that no optimised screen is required counts only while
     *  the car has a [gear]. After a restart of CarService with no gear and no speed Android's driving state is unknown and yet no
     *  restriction stands (seen on the emulator): that is a state not known, not a car in park. */
    fun restriction(said: Boolean?, gear: Reading?): Boolean? = if (said == false && gear !is Reading.Int32) null else said

    /** The screens that write may open only while the car says that no distraction optimisation is required;
     *  [required] is null while it has not said (no CarService, no restrictions read). */
    fun mayOpenSettings(required: Boolean?): Boolean = required == false

    /** Whether a screen may write: by the same rule, asked again at each write. */
    fun mayWrite(required: Boolean?): Boolean = mayOpenSettings(required)

    /** Whether an open screen that writes has to close: at once when the car requires an optimised one, and after
     *  [UNKNOWN_MAX_MS] when the car's state has not been known for [unknownMs]. */
    fun mustClose(required: Boolean?, unknownMs: Long): Boolean = required ?: (unknownMs >= UNKNOWN_MAX_MS)

    /** In mph where the car reads that, else in km/h: UN R39 5.2 knows no other unit, so not even where the car reads m/s.
     *  Rounded up to the next whole number, so it never shows less than was received; in reverse by its
     *  magnitude (the gear says reverse). A binary32 stands for every number that rounds to it, so the one next to it
     *  toward zero is rounded up: 50 km/h arrives as a value a hair above and reads 50, not 51. The cluster keeps the
     *  same rule (tests/fixtures/cluster/shown-speed.txt). */
    private fun speedText(r: Reading?, unit: Int?): String {
        if (r !is Reading.Float32 || r.value.isNaN() || r.value.isInfinite()) return NO_DATA
        val v = Math.abs(r.value)
        val mps = if (v == 0.0f) 0.0 else Math.nextDown(v).toDouble()
        val (value, name) = when (unit) {
            UNIT_MPH -> mps * 3600.0 / 1609.344 to "mph"
            else -> mps * 36.0 / 10.0 to "km/h"
        }
        return "${Math.ceil(value).toLong()} $name"
    }

    /** A set point's text: NO DATA with no reading, NOT IN TABLE with no grid or off it (G4), else its value, in
     *  Fahrenheit only as the vehicle's own point for it (none: in Celsius). */
    private fun temperatureText(r: Reading?, unit: Int?, grid: TempGrid?): String {
        if (r !is Reading.Float32) return NO_DATA
        if (grid == null || !grid.onGrid(r.value)) return NOT_IN_TABLE
        val f = if (unit == UNIT_FAHRENHEIT) grid.fahrenheitTenths(r.value) else null
        return if (f != null) "${tenth(f / 10.0)} $FAHRENHEIT" else "${tenth(r.value.toDouble())} $CELSIUS"
    }

    private fun gearText(r: Reading?): String = when (r) {
        is Reading.Int32 -> GEAR_LABELS[r.value] ?: NOT_IN_TABLE
        else -> NO_DATA
    }

    private fun telltale(r: Reading?): Telltale = when (r) {
        is Reading.Int32 -> when (r.value) {
            VehicleLightState.ON -> Telltale.ON
            VehicleLightState.OFF, VehicleLightState.DAYTIME_RUNNING -> Telltale.OFF
            else -> Telltale.NOT_IN_TABLE
        }
        else -> Telltale.NO_DATA
    }

    /** One decimal, a point whatever the locale. */
    private fun tenth(x: Double): String = String.format(Locale.ROOT, "%.1f", x)
}
