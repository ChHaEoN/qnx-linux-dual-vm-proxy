package sdv.cockpit

import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Bundle
import android.widget.Button
import android.widget.TextView

/**
 * The main screen: the driving values and the cockpit settings, each from the VHAL through CarReader and the model.
 * Its one input is the button that opens the settings screen (SettingsActivity); it writes nothing itself. Missing
 * permissions are asked for once at start; a permission a dialog cannot grant (a system one) comes from the priv-app
 * allowlist, and until then its values show NO DATA. The Orin's last status (StatusReceiver keeps it) is shown with its
 * age in sessions, and shown again whenever the store changes while the screen is up.
 */
class MainActivity : Activity() {

    private lateinit var reader: CarReader
    private lateinit var views: Map<String, TextView>
    private lateinit var telltale: TextView
    private lateinit var settingsState: TextView
    private lateinit var statusViews: Map<String, TextView>
    private lateinit var statusAge: TextView
    private val statusListener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> showStatus() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        views = mapOf(
            "speed" to findViewById(R.id.speed_value),
            "gearSelected" to findViewById(R.id.gear_selected_value),
            "gearCurrent" to findViewById(R.id.gear_current_value),
            "temperatureUnits" to findViewById(R.id.temperature_units_value),
            "distanceUnits" to findViewById(R.id.distance_units_value),
            "fuelVolumeUnits" to findViewById(R.id.fuel_volume_units_value),
            "tirePressureUnits" to findViewById(R.id.tire_pressure_units_value),
            "evBatteryUnits" to findViewById(R.id.ev_battery_units_value),
            "fuelConsumptionUnits" to findViewById(R.id.fuel_consumption_units_value),
            "speedUnits" to findViewById(R.id.speed_units_value),
            "temperatureRow1Left" to findViewById(R.id.temperature_row1_left_value),
            "temperatureRow1Right" to findViewById(R.id.temperature_row1_right_value),
        )
        telltale = findViewById(R.id.hazard_telltale)
        settingsState = findViewById(R.id.settings_state)
        statusViews = mapOf(
            "imageId" to findViewById(R.id.status_image_value),
            "scenario" to findViewById(R.id.status_scenario_value),
            "result" to findViewById(R.id.status_result_value),
            "link" to findViewById(R.id.status_link_value),
        )
        statusAge = findViewById(R.id.status_age_value)
        findViewById<Button>(R.id.open_settings).setOnClickListener {
            startActivity(Intent(this, SettingsActivity::class.java))
        }
        reader = CarReader(this) { readings, marker -> show(CockpitModel.screen(readings, marker, reader.grids)) }
        show(CockpitModel.screen(emptyMap(), null, emptyMap()))
        val missing = CarReader.PERMISSIONS.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), REQUEST_PERMISSIONS)
    }

    override fun onStart() {
        super.onStart()
        reader.start()
        StatusStore.prefs(this).registerOnSharedPreferenceChangeListener(statusListener)
        showStatus()
    }

    override fun onStop() {
        StatusStore.prefs(this).unregisterOnSharedPreferenceChangeListener(statusListener)
        reader.stop()
        super.onStop()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQUEST_PERMISSIONS) {
            reader.stop()
            reader.start()
        }
    }

    private fun show(s: Screen) {
        val texts = mapOf(
            "speed" to s.speed,
            "gearSelected" to s.gearSelected,
            "gearCurrent" to s.gearCurrent,
            "temperatureUnits" to s.temperatureUnits,
            "distanceUnits" to s.distanceUnits,
            "fuelVolumeUnits" to s.fuelVolumeUnits,
            "tirePressureUnits" to s.tirePressureUnits,
            "evBatteryUnits" to s.evBatteryUnits,
            "fuelConsumptionUnits" to s.fuelConsumptionUnits,
            "speedUnits" to s.speedUnits,
            "temperatureRow1Left" to s.temperatureRow1Left,
            "temperatureRow1Right" to s.temperatureRow1Right,
        )
        for ((name, view) in views) view.text = texts.getValue(name)
        telltale.setText(
            when (s.hazard) {
                Telltale.ON, Telltale.OFF -> R.string.hazard
                Telltale.NO_DATA -> R.string.hazard_no_data
                Telltale.NOT_IN_TABLE -> R.string.hazard_not_in_table
            },
        )
        telltale.setBackgroundColor(getColor(if (s.hazard.lit) R.color.telltale_on else R.color.telltale_off))
        settingsState.setText(if (s.settingsRestored) R.string.settings_restored else R.string.settings_not_restored)
    }

    private fun showStatus() {
        val (status, received) = StatusStore.load(this)
        val s = StatusModel.screen(status, received, StatusStore.session(this))
        val texts = mapOf("imageId" to s.imageId, "scenario" to s.scenario, "result" to s.result, "link" to s.link)
        for ((name, view) in statusViews) view.text = texts.getValue(name)
        statusAge.setText(
            when (s.age) {
                StatusAge.THIS_SESSION -> R.string.status_age_this
                StatusAge.EARLIER_SESSION -> R.string.status_age_earlier
                StatusAge.UNKNOWN -> R.string.status_age_unknown
                StatusAge.NONE -> R.string.status_age_none
            },
        )
    }

    private companion object {
        const val REQUEST_PERMISSIONS = 1
    }
}
