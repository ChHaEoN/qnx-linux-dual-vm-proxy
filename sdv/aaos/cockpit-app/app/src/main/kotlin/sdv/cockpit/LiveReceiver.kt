package sdv.cockpit

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.SystemClock

/**
 * The Orin's live record, as sdv-cockpit-push sends it: one explicit broadcast with [LiveChannel.ACTION]. Not exported,
 * as [StatusReceiver] is not. It reads only the three keys, each as a string; a record the model refuses leaves the last
 * one as it was. The result code is [StatusChannel.TAKEN] once the record is kept, [StatusChannel.REFUSED] otherwise.
 */
class LiveReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        resultCode = StatusChannel.REFUSED
        if (intent.action != LiveChannel.ACTION) return
        val extras = intent.extras ?: return
        val taken = HashMap<String, String?>()
        try {
            for (k in LiveChannel.KEYS) if (extras.containsKey(k)) taken[k] = extras.getString(k)
        } catch (e: RuntimeException) {
            return      // extras that cannot be read: nothing taken
        }
        LiveStore.keep(LiveModel.accept(taken) ?: return, SystemClock.elapsedRealtime())
        resultCode = StatusChannel.TAKEN
    }
}

/** The last accepted record and when it came, in the app's memory only: a record of an earlier process is too old to
 *  show anyway. Used on the main thread only. */
object LiveStore {
    private var last: OrinLive? = null
    private var at = 0L
    private var silent = false
    private val listeners = LinkedHashSet<() -> Unit>()

    fun keep(live: OrinLive, now: Long) {
        last = live
        at = now
        silent = false
        for (l in listeners.toList()) l()
    }

    fun screen(speedUnit: Int?): LiveScreen {
        val s = LiveModel.screen(last, if (last == null) null else SystemClock.elapsedRealtime() - at, speedUnit)
        if (s.orin == Heard.SILENT && !silent) FaultKeeper.note("orin-link", "silent")
        silent = s.orin == Heard.SILENT
        return s
    }

    fun listen(l: () -> Unit) {
        listeners.add(l)
    }

    fun unlisten(l: () -> Unit) {
        listeners.remove(l)
    }
}
