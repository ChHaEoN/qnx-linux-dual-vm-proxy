package sdv.cockpit

import android.app.Activity
import android.database.ContentObserver
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

/**
 * The settings screen: one row per settable entry of the cockpit table (the six settable display units and the row-1
 * set points), each with the value CarReader reads back and its buttons: one per allowed value, or lower and raise for
 * a set point, which step by the area's grid from the VHAL's config (none: NOT IN TABLE, and a tap is refused). A tap
 * asks WriteModel for the write and hands what it returns to CarWriter, or shows why there is none; nothing is written
 * when the screen is created, started or resumed. The value shown is always the one read back, never the one asked
 * for. Not marked distraction optimised: it closes itself as soon as the car requires a screen that is, so the main
 * screen is back before CarService stops this one, and when the car's state is not known for a short time; until it is
 * known nothing is written. Until the board's pass over the saved settings has ended it says so (RestoreModel), and it
 * follows that while it is open.
 */
class SettingsActivity : Activity() {

    private lateinit var reader: CarReader
    private lateinit var writer: CarWriter
    private lateinit var status: TextView
    private val values = HashMap<String, TextView>()
    private lateinit var notRestored: TextView
    private val restore = object : ContentObserver(Handler(Looper.getMainLooper())) {
        override fun onChange(selfChange: Boolean) = showRestore()
    }
    private var readings: Map<PropKey, Reading> = emptyMap()
    private var grids: Map<Int, TempGrid> = emptyMap()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_settings)
        status = findViewById(R.id.write_status)
        notRestored = findViewById(R.id.not_restored)
        val rows: LinearLayout = findViewById(R.id.settings_rows)
        for (e in WriteModel.SETTABLE) rows.addView(row(e))
        reader = CarReader(this) { r ->
            readings = r
            grids = reader.grids
            show(CockpitModel.screen(r, grids))
        }
        reader.onLocked = { finish() }
        writer = CarWriter({ reader.propertyManagerToWrite }) { ok ->
            if (!isDestroyed) status.setText(if (ok) R.string.write_taken else R.string.write_failed)
        }
        show(CockpitModel.screen(emptyMap(), emptyMap()))
    }

    override fun onStart() {
        super.onStart()
        reader.start()
        contentResolver.registerContentObserver(Settings.Global.getUriFor(RestoreModel.SETTING), false, restore)
        showRestore()
    }

    override fun onStop() {
        contentResolver.unregisterContentObserver(restore)
        reader.stop()
        super.onStop()
    }

    override fun onDestroy() {
        writer.close()
        super.onDestroy()
    }

    /** One entry's row: its label, the value read back, and its buttons. */
    private fun row(e: Entry): LinearLayout {
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        row.setPadding(0, 8, 0, 8)
        row.addView(label(getString(LABELS.getValue(e.key)), R.color.label), weighted())
        val value = label("", R.color.text)
        values[e.key] = value
        row.addView(value, weighted())
        if (e.kind == Kind.TEMP) {
            val at = PropKey(e.propId, e.area)
            val lower = button(getString(R.string.lower))
            lower.setOnClickListener { request(WriteModel.step(e.key, readings[at], -1, grids)) }
            val raise = button(getString(R.string.raise))
            raise.setOnClickListener { request(WriteModel.step(e.key, readings[at], 1, grids)) }
            row.addView(lower)
            row.addView(raise)
        } else {
            for (choice in WriteModel.choices(e)) {
                val b = button(CockpitModel.unitText(e, choice))
                b.setOnClickListener { request(WriteModel.plan(e.key, choice, grids)) }
                row.addView(b)
            }
        }
        return row
    }

    /** The one route to a write, run only from a button's tap. */
    private fun request(r: WriteResult) {
        when (r) {
            is WriteResult.Set -> {
                status.setText(R.string.write_asked)
                writer.write(r)
            }
            is WriteResult.Refused -> status.setText(refusalText(r.why))
        }
    }

    private fun refusalText(why: Refusal): Int = when (why) {
        Refusal.FORBIDDEN -> R.string.refused_forbidden
        Refusal.NOT_SETTABLE -> R.string.refused_not_settable
        Refusal.WRONG_KIND -> R.string.refused_wrong_kind
        Refusal.NOT_ALLOWED -> R.string.refused_not_allowed
        Refusal.NOT_FINITE -> R.string.refused_not_finite
        Refusal.OFF_GRID -> R.string.refused_off_grid
        Refusal.NO_VALUE -> R.string.refused_no_value
        Refusal.NO_RANGE -> R.string.refused_no_range
    }

    private fun showRestore() {
        val ended = RestoreModel.ended(Settings.Global.getString(contentResolver, RestoreModel.SETTING), StatusStore.session(this))
        notRestored.visibility = if (ended) View.GONE else View.VISIBLE
    }

    private fun show(s: Screen) {
        for ((key, view) in values) view.text = FIELDS.getValue(key)(s)
    }

    private fun label(text: String, color: Int): TextView {
        val t = TextView(this)
        t.text = text
        t.setTextColor(getColor(color))
        t.textSize = TEXT_SP
        return t
    }

    private fun button(text: String): Button {
        val b = Button(this)
        b.text = text
        b.textSize = TEXT_SP
        b.isAllCaps = false
        return b
    }

    private fun weighted() = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)

    companion object {
        private const val TEXT_SP = 24f

        /** Each settable row's label. */
        val LABELS: Map<String, Int> = mapOf(
            "0x1140050e" to R.string.temperature_units,
            "0x11400600" to R.string.distance_units,
            "0x11400601" to R.string.fuel_volume_units,
            "0x11400602" to R.string.tire_pressure_units,
            "0x11400603" to R.string.ev_battery_units,
            "0x11200604" to R.string.fuel_consumption_units,
            "0x15600503:0x1" to R.string.temperature_row1_left,
            "0x15600503:0x4" to R.string.temperature_row1_right,
        )

        /** Each settable row's value as the model shows it from the readings. */
        private val FIELDS: Map<String, (Screen) -> String> = mapOf(
            "0x1140050e" to Screen::temperatureUnits,
            "0x11400600" to Screen::distanceUnits,
            "0x11400601" to Screen::fuelVolumeUnits,
            "0x11400602" to Screen::tirePressureUnits,
            "0x11400603" to Screen::evBatteryUnits,
            "0x11200604" to Screen::fuelConsumptionUnits,
            "0x15600503:0x1" to Screen::temperatureRow1Left,
            "0x15600503:0x4" to Screen::temperatureRow1Right,
        )
    }
}
