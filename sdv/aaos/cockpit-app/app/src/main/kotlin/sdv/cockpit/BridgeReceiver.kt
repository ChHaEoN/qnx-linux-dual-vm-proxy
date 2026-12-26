package sdv.cockpit

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.SystemClock

/**
 * The AAOS bridge's beat, as the sink on the Orin sends it through its root adb shell. The main screen and the links page
 * each register one while they are shown, so a beat never starts the app. Not exported: only the app's own uid, the system or root reaches it.
 */
class BridgeReceiver(private val onBeat: () -> Unit) : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != BridgeChannel.ACTION) return
        val now = SystemClock.elapsedRealtime()
        val beat = try {
            val until = if (intent.hasExtra(BridgeChannel.UNTIL)) intent.getLongExtra(BridgeChannel.UNTIL, -1) else null
            BridgeModel.accept(intent.getStringExtra(BridgeChannel.ROWS), until, now)
        } catch (e: RuntimeException) {
            return      // extras that cannot be read: nothing taken
        }
        BridgeStore.keep(beat ?: return, now)
        onBeat()
    }

    fun register(context: Context) {
        context.registerReceiver(this, IntentFilter(BridgeChannel.ACTION), Context.RECEIVER_NOT_EXPORTED)
    }
}

/** The last beat, in the app's memory only. Used on the main thread only. */
object BridgeStore {
    var beat: Beat? = null
        private set
    private var namedAt: Long? = null

    fun keep(new: Beat, now: Long) {
        beat = new
        if (new.rows.isNotEmpty()) namedAt = now
    }

    /** [readings] as [BridgeModel.live] leaves them now. */
    fun live(readings: Map<PropKey, Reading>): Map<PropKey, Reading> = BridgeModel.live(readings, beat, SystemClock.elapsedRealtime())

    /** How long the last beat's rows are still current, in ms; null when they are not. */
    fun leftMs(): Long? = beat?.let { it.untilMs - SystemClock.elapsedRealtime() }?.takeIf { it >= 0 }

    /** The links page's line now. */
    fun link(): BridgeLink {
        val now = SystemClock.elapsedRealtime()
        return BridgeModel.link(beat, now, namedAt?.let { now - it })
    }
}
