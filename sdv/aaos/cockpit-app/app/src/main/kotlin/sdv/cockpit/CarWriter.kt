package sdv.cockpit

import android.car.Car
import android.car.hardware.property.CarPropertyManager
import android.os.Handler
import android.os.Looper
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * The app's one write to the VHAL, through CarService's CarPropertyManager. It takes only what WriteModel planned and
 * sets that property, area and value, off the main thread (a set is a call into CarService that may block), then tells
 * [done] on the main thread whether CarService took the call. It shows no value: the screen shows what CarReader
 * reads back.
 *
 * [manager] gives CarReader's manager while CarService is connected and says that no distraction optimised screen is
 * required, null otherwise; with none, nothing is set and [done] gets false. A set that throws (a permission not held, a property not available, CarService gone) gets false.
 */
class CarWriter(private val manager: () -> CarPropertyManager?, private val done: (Boolean) -> Unit) {

    private val worker: ExecutorService = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    fun write(w: WriteResult.Set) {
        val m = manager()
        if (m == null) {
            done(false)
            return
        }
        worker.execute {
            val ok = try {
                set(m, w)
            } catch (e: Exception) {
                false
            }
            main.post { done(ok) }
        }
    }

    /** Ends the worker; a set already running finishes, and its result is still posted. */
    fun close() {
        worker.shutdown()
    }

    private fun set(m: CarPropertyManager, w: WriteResult.Set): Boolean {
        when (val v = w.value) {
            is Reading.Int32 -> m.setIntProperty(w.propId, w.area, v.value)
            is Reading.Float32 -> m.setFloatProperty(w.propId, w.area, v.value)
            is Reading.Bool -> m.setBooleanProperty(w.propId, w.area, v.value)
            Reading.Unavailable -> return false
        }
        return true
    }

    companion object {
        /** Not in the SDK's android.car.jar: expected to be a system permission (not read on an image). */
        const val PERMISSION_VENDOR_EXTENSION = "android.car.permission.CAR_VENDOR_EXTENSION"

        /**
         * Every permission the settable rows' writes name, from memory of the platform's property table (not read on an
         * image): every display unit but the temperature's needs CONTROL_CAR_DISPLAY_UNITS with CAR_VENDOR_EXTENSION;
         * the temperature's display unit and the row-1 set points need CONTROL_CAR_CLIMATE, which the reads ask for
         * too.
         */
        val PERMISSIONS: List<String> = listOf(
            Car.PERMISSION_CONTROL_DISPLAY_UNITS,
            PERMISSION_VENDOR_EXTENSION,
            CarReader.PERMISSION_CONTROL_CAR_CLIMATE,
        )
    }
}
