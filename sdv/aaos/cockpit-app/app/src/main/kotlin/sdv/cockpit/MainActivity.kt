package sdv.cockpit

import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.SystemClock
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.TextView

/**
 * The main screen: the driving values, the speed's unit and the row-1 set points, each from the VHAL through CarReader
 * and the model. The bridge's rows (speed, gear, hazard) are shown only while the bridge's beat names them (BridgeStore), and go
 * at the time that beat gave them: the VHAL holds their last values for ever. Its two inputs are the buttons that open the settings screen
 * (SettingsActivity), off, with the reason under it, while the car requires a distraction optimised screen or has not
 * said, and the links and updates page (LinksActivity); it writes nothing itself. The speed warning is the Orin's (LiveStore), and goes out by itself once
 * its record is too old. Missing permissions are asked for once at start; a permission a dialog cannot grant (a system
 * one) comes from the priv-app allowlist, and until then its values show NO DATA. The Orin's last status is on the links
 * and updates page. A third button, there while the Orin has told of an update, opens the update page (UpdateActivity); it
 * is off as the settings' is, and coloured while an offer waits for the user. While an update runs or has failed, one line
 * says so, whether the car is parked or not: it tells of a function that is missing. Another line does the same for an app of
 * the vehicle's computer that does not run (StatusStore).
 */
class MainActivity : Activity() {

    private lateinit var reader: CarReader
    private lateinit var views: Map<String, TextView>
    private lateinit var telltale: ImageView
    private lateinit var hazardUnknown: TextView
    private lateinit var openSettings: Button
    private lateinit var openUpdate: Button
    private lateinit var updateNotice: TextView
    private lateinit var appNotice: TextView
    private lateinit var settingsLocked: TextView
    private lateinit var overspeed: TextView
    private var readings: Map<PropKey, Reading> = emptyMap()
    private var before: Map<PropKey, Reading> = emptyMap()
    private var leftAt = 0L
    private var leftBeat: Beat? = null
    private val expiry = Runnable { showCar() }
    private val bridge = BridgeReceiver { showCar() }
    private val live: () -> Unit = {
        showLive()
        showUpdate()
        showApp()
    }
    private val updateListener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> showUpdate() }
    private val statusListener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> showApp() }
    private val tick = object : Runnable {
        override fun run() {
            showCar()
            showLive()
            showUpdate()
            showApp()
            overspeed.postDelayed(this, LinksActivity.TICK_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        views = mapOf(
            "speed" to findViewById(R.id.speed_value),
            "gearSelected" to findViewById(R.id.gear_selected_value),
            "gearCurrent" to findViewById(R.id.gear_current_value),
            "speedUnits" to findViewById(R.id.speed_units_value),
            "temperatureRow1Left" to findViewById(R.id.temperature_row1_left_value),
            "temperatureRow1Right" to findViewById(R.id.temperature_row1_right_value),
        )
        telltale = findViewById(R.id.hazard_telltale)
        hazardUnknown = findViewById(R.id.hazard_unknown)
        openSettings = findViewById(R.id.open_settings)
        openSettings.isEnabled = CockpitModel.mayOpenSettings(null)
        openSettings.setOnClickListener {
            startActivity(Intent(this, SettingsActivity::class.java))
        }
        updateNotice = findViewById(R.id.update_notice)
        appNotice = findViewById(R.id.app_notice)
        openUpdate = findViewById(R.id.open_update)
        openUpdate.isEnabled = CockpitModel.mayOpenSettings(null)
        openUpdate.setOnClickListener {
            startActivity(Intent(this, UpdateActivity::class.java))
        }
        settingsLocked = findViewById(R.id.settings_locked)
        overspeed = findViewById(R.id.overspeed_telltale)
        findViewById<Button>(R.id.open_links).setOnClickListener {
            startActivity(Intent(this, LinksActivity::class.java))
        }
        reader = CarReader(this) { r ->
            readings = r
            showCar()
            showLive()
        }
        reader.onRestricted = {
            openSettings.isEnabled = CockpitModel.mayOpenSettings(it)
            openUpdate.isEnabled = CockpitModel.mayOpenSettings(it)
            settingsLocked.text = ""
        }
        reader.onLocked = {
            settingsLocked.setText(if (reader.restricted == true) R.string.settings_driving else R.string.settings_unknown)
        }
        show(CockpitModel.screen(emptyMap(), emptyMap()))
        val missing = CarReader.PERMISSIONS.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), REQUEST_PERMISSIONS)
    }

    override fun onStart() {
        super.onStart()
        reader.start()
        bridge.register(this)
        LiveStore.listen(live)
        UpdateStore.prefs(this).registerOnSharedPreferenceChangeListener(updateListener)
        StatusStore.prefs(this).registerOnSharedPreferenceChangeListener(statusListener)
        showUpdate()
        showApp()
        tick.run()
    }

    override fun onStop() {
        overspeed.removeCallbacks(tick)
        overspeed.removeCallbacks(expiry)
        LiveStore.unlisten(live)
        UpdateStore.prefs(this).unregisterOnSharedPreferenceChangeListener(updateListener)
        StatusStore.prefs(this).unregisterOnSharedPreferenceChangeListener(statusListener)
        unregisterReceiver(bridge)
        before = shown()
        leftBeat = BridgeStore.beat
        leftAt = SystemClock.elapsedRealtime()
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

    /** The readings, and for a moment after a return those from before it. */
    private fun shown() = BridgeModel.returned(readings, before, leftBeat, leftAt, SystemClock.elapsedRealtime())

    /** The car's values now, and once more at the moment the last beat's rows end. */
    private fun showCar() {
        show(CockpitModel.screen(BridgeStore.live(shown()), reader.grids))
        overspeed.removeCallbacks(expiry)
        BridgeStore.leftMs()?.let { overspeed.postDelayed(expiry, it + 1) }
    }

    private fun show(s: Screen) {
        val texts = mapOf(
            "speed" to s.speed,
            "gearSelected" to s.gearSelected,
            "gearCurrent" to s.gearCurrent,
            "speedUnits" to s.speedUnits,
            "temperatureRow1Left" to s.temperatureRow1Left,
            "temperatureRow1Right" to s.temperatureRow1Right,
        )
        for ((name, view) in views) view.text = texts.getValue(name)
        telltale.visibility = if (s.hazard.lit) View.VISIBLE else View.INVISIBLE
        val unknown = when (s.hazard) {
            Telltale.ON, Telltale.OFF -> null
            Telltale.NO_DATA -> R.string.hazard_no_data
            Telltale.NOT_IN_TABLE -> R.string.hazard_not_in_table
        }
        hazardUnknown.text = unknown?.let { getString(it) }.orEmpty()
    }

    private fun showLive() {
        val s = LiveStore.screen(CockpitModel.speedUnit(shown()))
        overspeed.visibility = if (s.overspeed == Live.YES) View.VISIBLE else View.GONE
        overspeed.text = getString(R.string.overspeed, s.limit)
    }

    private fun showUpdate() {
        val u = UpdateStore.load(this)
        openUpdate.visibility = if (u == null) View.GONE else View.VISIBLE
        val open = u != null && UpdateModel.open(u, UpdateStore.answer(this, u))
        openUpdate.setTextColor(getColorStateList(if (open) R.color.update_button_open else R.color.update_button))
        val s = LiveStore.screen(null)
        val notice = u?.let { UpdateModel.notice(it, s.orin) }
        updateNotice.visibility = if (notice == null) View.GONE else View.VISIBLE
        updateNotice.text = when (notice) {
            Notice.RUNNING -> getString(R.string.update_running)
            Notice.UNKNOWN -> updateUnknown(this, s)
            Notice.FAILED -> getString(R.string.update_failed_notice, UpdateModel.shortName(u))
            null -> ""
        }
    }

    private fun showApp() {
        val app = StatusModel.appNotice(StatusStore.load(this).first?.app, LiveStore.screen(null).orin)
        val name = app?.name?.let { StatusModel.appWords(it) }
        appNotice.visibility = if (name == null) View.GONE else View.VISIBLE
        appNotice.text = when (app?.state) {
            StatusChannel.MISSING -> getString(R.string.app_missing, name)
            StatusChannel.MISSING_UNTIL_PARKED -> getString(R.string.app_missing_until_parked, name)
            StatusChannel.NOT_KNOWN -> getString(R.string.app_not_known, name)
            else -> ""
        }
    }

    private companion object {
        const val REQUEST_PERMISSIONS = 1
    }
}
