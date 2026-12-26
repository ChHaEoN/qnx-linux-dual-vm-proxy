package sdv.cockpit

import android.app.Activity
import android.content.SharedPreferences
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.TextView

/**
 * The links and updates page: whether the bridge's vehicle values are current (BridgeStore), whether the records of the
 * Orin's push keep arriving, which is another program's link, the Orin's cloud link, the speed limit and its warning
 * (LiveStore), and the Orin's last status with its age in sessions (StatusStore), shown again whenever a store changes.
 * Below them, only while there is one to show (StatusModel.refusal), stands the last wish from the cloud that the car
 * refused, and why: both words are this app's own.
 * The limit is in the car's speed unit, read through CarReader. It writes nothing; its one input closes it. While it is
 * up it looks again every [TICK_MS], so a record that stops coming goes out by itself.
 */
class LinksActivity : Activity() {

    private lateinit var liveViews: Map<String, TextView>
    private lateinit var statusViews: Map<String, TextView>
    private lateinit var statusAge: TextView
    private lateinit var refusal: TextView
    private var status: OrinStatus? = null
    private var age = StatusAge.NONE
    private lateinit var reader: CarReader
    private var speedUnit: Int? = null
    private val live: () -> Unit = { showLive() }
    private val bridge = BridgeReceiver { showLive() }
    private val statusListener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> showStatus() }
    private val tick = object : Runnable {
        override fun run() {
            showLive()
            statusAge.postDelayed(this, TICK_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_links)
        liveViews = mapOf(
            "bridge" to findViewById(R.id.link_bridge_value),
            "orin" to findViewById(R.id.link_orin_value),
            "cloud" to findViewById(R.id.link_cloud_value),
            "limit" to findViewById(R.id.speed_limit_value),
            "warning" to findViewById(R.id.speed_warning_value),
        )
        statusViews = mapOf(
            "imageId" to findViewById(R.id.status_image_value),
            "scenario" to findViewById(R.id.status_scenario_value),
            "result" to findViewById(R.id.status_result_value),
            "link" to findViewById(R.id.status_link_value),
        )
        statusAge = findViewById(R.id.status_age_value)
        refusal = findViewById(R.id.wish_refused)
        findViewById<Button>(R.id.close_links).setOnClickListener { finish() }
        reader = CarReader(this) { readings ->
            speedUnit = CockpitModel.speedUnit(readings)
            showLive()
        }
    }

    override fun onStart() {
        super.onStart()
        reader.start()
        bridge.register(this)
        StatusStore.prefs(this).registerOnSharedPreferenceChangeListener(statusListener)
        showStatus()
        LiveStore.listen(live)
        tick.run()
    }

    override fun onStop() {
        statusAge.removeCallbacks(tick)
        LiveStore.unlisten(live)
        unregisterReceiver(bridge)
        reader.stop()
        StatusStore.prefs(this).unregisterOnSharedPreferenceChangeListener(statusListener)
        super.onStop()
    }

    private fun showLive() {
        val s = LiveStore.screen(speedUnit)
        val b = BridgeStore.link()
        val texts = mapOf(
            "bridge" to when (b.state) {
                BridgeState.CURRENT -> getString(R.string.bridge_current)
                BridgeState.IN_PART -> getString(R.string.bridge_in_part)
                BridgeState.SILENT -> getString(R.string.bridge_silent, b.silentS)
                BridgeState.NEVER -> getString(R.string.orin_never)
            },
            "orin" to when (s.orin) {
                Heard.RECEIVING -> getString(R.string.orin_receiving)
                Heard.SILENT -> getString(R.string.orin_silent, s.silentS)
                Heard.NEVER -> getString(R.string.orin_never)
            },
            "cloud" to word(s.cloud, R.string.cloud_up, R.string.cloud_down),
            "limit" to s.limit,
            "warning" to word(s.overspeed, R.string.warning_on, R.string.warning_off),
        )
        for ((name, view) in liveViews) view.text = texts.getValue(name)
        statusViews.getValue("link").text = StatusModel.screen(status, null, null, s.orin).link       // it goes with the Orin's word
        showRefusal(s.orin)
    }

    private fun showRefusal(orin: Heard) {
        val r = StatusModel.refusal(status, age, StatusStore.ageMs(this), orin)
        refusal.visibility = if (r == null) View.GONE else View.VISIBLE
        refusal.text = r?.let { getString(R.string.wish_refused, getString(WISH_SETTINGS.getValue(it.key)), getString(WISH_WORDS.getValue(it.reason))) }
    }

    private fun showStatus() {
        val (status, received) = StatusStore.load(this)
        val s = StatusModel.screen(status, received, StatusStore.session(this), LiveStore.screen(null).orin)
        this.status = status
        age = s.age
        val texts = mapOf("imageId" to s.imageId, "scenario" to s.scenario, "result" to result(s.result), "link" to s.link)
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

    private fun word(state: Live, yes: Int, no: Int): String = when (state) {
        Live.YES -> getString(yes)
        Live.NO -> getString(no)
        Live.NO_DATA -> CockpitModel.NO_DATA
    }

    private fun result(value: String): String = when (value) {
        "applied" -> getString(R.string.result_applied)
        "rolled-back" -> getString(R.string.result_rolled_back)
        "refused" -> getString(R.string.result_refused)
        else -> value       // NO DATA
    }

    companion object {
        const val TICK_MS = 1000L

        /** A refused wish's setting, by the settings screen's labels; a set point's row label needs its quantity here. */
        private val WISH_SETTINGS: Map<String, Int> = SettingsActivity.LABELS + mapOf(
            "0x15600503:0x1" to R.string.wish_temperature_left,
            "0x15600503:0x4" to R.string.wish_temperature_right,
        )

        /** Why it was refused, for each of [StatusChannel.WISH_REASONS]. */
        private val WISH_WORDS: Map<String, Int> = mapOf(
            "superseded_local" to R.string.wish_superseded,
            "not_allowed" to R.string.wish_not_allowed,
            "out_of_range" to R.string.wish_not_allowed,
            "expired" to R.string.wish_expired,
            "apply_failed" to R.string.wish_apply_failed,
            "busy_scenario" to R.string.wish_busy,
            "not_standing" to R.string.wish_not_standing,
        )
    }
}
