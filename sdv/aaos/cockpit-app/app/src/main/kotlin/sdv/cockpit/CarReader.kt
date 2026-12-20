package sdv.cockpit

import android.car.Car
import android.car.hardware.CarPropertyConfig
import android.car.hardware.CarPropertyValue
import android.car.hardware.property.CarPropertyManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper

/**
 * The app's read of the VHAL, through CarService's CarPropertyManager. Read only: it subscribes to the properties the
 * screen shows and keeps each one's last reading; it never writes a property. CarWriter, the app's one write, uses
 * the same manager through [propertyManager].
 *
 * A property whose permission is not granted, that the car does not list, whose subscription is refused, or that
 * reports an error or a status other than available is kept as [Reading.Unavailable], so the model shows NO DATA.
 * `vendor.sdv.units_restored` is not read here: the marker is passed to [onChange] as null (not read), so the screen
 * marks the settings not yet restored.
 *
 * The set points' grid comes from HVAC_TEMPERATURE_SET's config, the same `getCarPropertyConfig` reply that decides
 * whether the property is read: its configArray and each row-1 area's min and max, judged by TempGrid (G1-G3). It is
 * read once per CarService connection, before the subscription, and kept in [grids]; a config the VHAL changes later is
 * not followed.
 */
class CarReader(private val context: Context, private val onChange: (Map<PropKey, Reading>, String?) -> Unit) {

    /** One subscription: a property, the areas the screen shows, and the permissions any one of which reads it. */
    private class Read(val propId: Int, val areas: IntArray, val rate: Float, val permissions: List<String>)

    private val handler = Handler(Looper.getMainLooper())
    private val readings = HashMap<PropKey, Reading>()
    private var car: Car? = null
    private var manager: CarPropertyManager? = null

    /** The manager while CarService is connected and the reads are subscribed; null before, after stop() and lost(). */
    val propertyManager: CarPropertyManager? get() = manager

    /** Each row-1 area's set point grid from the config read at subscribe; an area with none is absent. Empty before
     *  the config is read, when it is not (no permission, not listed, an error), and after stop() and lost(); each
     *  subscribe empties it first, so no grid outlives the connection it was read on. */
    var grids: Map<Int, TempGrid> = emptyMap()
        private set

    private val callback = object : CarPropertyManager.CarPropertyEventCallback {
        override fun onChangeEvent(value: CarPropertyValue<*>) {
            handler.post { if (manager != null) take(value) }
        }

        override fun onErrorEvent(propId: Int, areaId: Int) {
            handler.post { if (manager != null) put(PropKey(propId, areaId), Reading.Unavailable) }
        }
    }

    fun start() {
        if (car != null) return
        // Not waiting, so the main thread is never held for CarService; until the listener reports it ready, the
        // screen shows NO DATA.
        car = Car.createCar(context, handler, Car.CAR_WAIT_TIMEOUT_DO_NOT_WAIT) { c, ready ->
            if (ready) subscribe(c) else lost()
        }
    }

    fun stop() {
        manager?.unsubscribePropertyEvents(callback)
        manager = null
        grids = emptyMap()
        car?.disconnect()
        car = null
        readings.clear()
        onChange(HashMap(readings), null)
    }

    private fun subscribe(c: Car) {
        val m = c.getCarManager(CarPropertyManager::class.java)
        manager = m
        grids = emptyMap()
        for (r in READS) {
            if (m == null || !readable(m, r)) for (a in r.areas) readings[PropKey(r.propId, a)] = Reading.Unavailable
        }
        onChange(HashMap(readings), null)
    }

    /** Subscribes r when one of its permissions is granted and the car lists it; false when it is not read. */
    private fun readable(m: CarPropertyManager, r: Read): Boolean {
        if (r.permissions.none { context.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }) return false
        return try {
            val config = m.getCarPropertyConfig(r.propId) ?: return false
            if (r.propId == ROW1_LEFT.propId) grids = gridsOf(config, r.areas)
            m.subscribePropertyEvents(r.propId, r.rate, callback)
        } catch (e: RuntimeException) {
            false
        }
    }

    /** The set point grid of each of [areas] from HVAC_TEMPERATURE_SET's config: its configArray and the areas' min
     *  and max as the config lists them (TempGrid.byArea). None when reading the config throws, so the set points are
     *  still subscribed and a tap is refused. */
    private fun gridsOf(config: CarPropertyConfig<*>, areas: IntArray): Map<Int, TempGrid> = try {
        val limits = config.areaIdConfigs.associate { it.areaId to AreaLimits.of(it.minValue, it.maxValue) }
        TempGrid.byArea(config.configArray.toList(), limits, areas)
    } catch (e: RuntimeException) {
        emptyMap()
    }

    /** CarService went away: every value is unavailable until it is back. */
    private fun lost() {
        manager = null
        grids = emptyMap()
        for (r in READS) for (a in r.areas) readings[PropKey(r.propId, a)] = Reading.Unavailable
        onChange(HashMap(readings), null)
    }

    private fun take(v: CarPropertyValue<*>) {
        val key = PropKey(v.propertyId, v.areaId)
        if (v.propertyStatus != CarPropertyValue.STATUS_AVAILABLE) {
            put(key, Reading.Unavailable)
            return
        }
        put(
            key,
            when (val x = v.value) {
                is Int -> Reading.Int32(x)
                is Float -> Reading.Float32(x)
                is Boolean -> Reading.Bool(x)
                else -> Reading.Unavailable
            },
        )
    }

    private fun put(key: PropKey, r: Reading) {
        readings[key] = r
        onChange(HashMap(readings), null)
    }

    companion object {
        /** Not in the SDK's android.car.jar: expected to be system permissions (not read on an image). */
        const val PERMISSION_EXTERIOR_LIGHTS = "android.car.permission.CAR_EXTERIOR_LIGHTS"
        const val PERMISSION_CONTROL_CAR_CLIMATE = "android.car.permission.CONTROL_CAR_CLIMATE"

        /** Every permission the reads below name: the manifest's list. */
        val PERMISSIONS: List<String> = listOf(
            Car.PERMISSION_SPEED,
            Car.PERMISSION_POWERTRAIN,
            PERMISSION_EXTERIOR_LIGHTS,
            Car.PERMISSION_READ_DISPLAY_UNITS,
            PERMISSION_CONTROL_CAR_CLIMATE,
        )

        private val GLOBAL = intArrayOf(0)
        private val ROW1_LEFT = CockpitTable.entry("0x15600503:0x1")
        private val ROW1_RIGHT = CockpitTable.entry("0x15600503:0x4")

        private const val ON_CHANGE = CarPropertyManager.SENSOR_RATE_ONCHANGE
        private const val UI_RATE = CarPropertyManager.SENSOR_RATE_UI   // R2 is continuous: the SDK's UI rate

        private val READS: List<Read> = listOf(
            Read(VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY, GLOBAL, UI_RATE, listOf(Car.PERMISSION_SPEED)),
            Read(VhalRows.R4_GEAR_SELECTION, GLOBAL, ON_CHANGE, listOf(Car.PERMISSION_POWERTRAIN)),
            Read(VhalRows.R5_CURRENT_GEAR, GLOBAL, ON_CHANGE, listOf(Car.PERMISSION_POWERTRAIN)),
            Read(VhalRows.R6_HAZARD_LIGHTS_STATE, GLOBAL, ON_CHANGE, listOf(PERMISSION_EXTERIOR_LIGHTS)),
        ) + CockpitTable.ENTRIES.filter { it.kind != Kind.TEMP }.map { e ->
            val perms = if (e.key == "0x1140050e") {
                listOf(PERMISSION_CONTROL_CAR_CLIMATE, Car.PERMISSION_READ_DISPLAY_UNITS)
            } else {
                listOf(Car.PERMISSION_READ_DISPLAY_UNITS)
            }
            Read(e.propId, GLOBAL, ON_CHANGE, perms)
        } + Read(
            ROW1_LEFT.propId,
            intArrayOf(ROW1_LEFT.area, ROW1_RIGHT.area),
            ON_CHANGE,
            listOf(PERMISSION_CONTROL_CAR_CLIMATE),
        )
    }
}
