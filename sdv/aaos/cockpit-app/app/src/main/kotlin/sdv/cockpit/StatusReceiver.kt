package sdv.cockpit

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.os.SystemClock
import android.provider.Settings

/**
 * The Orin's status, as sdv/aaos/app_status.py sends it: one explicit broadcast with [StatusChannel.ACTION]. The
 * receiver is not exported, so only the app's own uid, the system or root (the Orin's root adb) can reach it. It reads
 * only the allowlisted keys, each as a string or a null; a value of another type (but in the refused wish, which is then left out), or a status the
 * model refuses, leaves the last status as it was. Every other key is never read. An accepted status replaces the stored one, but for
 * the app's name when it has none (StatusModel.after), with the session it arrived in. The result code `am broadcast` prints back to the sender is [StatusChannel.TAKEN] only once
 * the status is written to the app's preferences file, and [StatusChannel.REFUSED] on every other way out, a failed
 * write included (on a broadcast that is not ordered, setting it only logs an error: from memory of the platform, not
 * checked on the emulator).
 */
class StatusReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        resultCode = StatusChannel.REFUSED
        if (intent.action != StatusChannel.ACTION) return
        val extras = intent.extras ?: return
        val taken = HashMap<String, Any?>()
        try {
            for (k in StatusChannel.KEYS) {
                if (!extras.containsKey(k)) continue
                @Suppress("DEPRECATION")
                taken[k] = extras.get(k)
            }
        } catch (e: RuntimeException) {
            return      // extras that cannot be read: nothing taken
        }
        val status = StatusModel.accept(StatusModel.texts(taken) ?: return) ?: return
        if (!StatusStore.save(context, status)) return
        resultCode = StatusChannel.TAKEN
    }
}

/** Where the last accepted status is kept: the app's own preferences, with the session it arrived in. */
object StatusStore {
    private const val PREFS = "orin_status"
    private const val SESSION = "session"
    private const val RECEIVED_MS = "received_ms"

    fun prefs(context: Context): SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** The device's current session: Android's boot count, or null when the device does not give it. */
    fun session(context: Context): Int? {
        val n = Settings.Global.getInt(context.contentResolver, Settings.Global.BOOT_COUNT, -1)
        return if (n >= 0) n else null
    }

    /** Replaces the stored status as [StatusModel.after] has it, with its session, in one synchronous write; true only when the write reached
     *  the preferences file. When it fails, the preferences in memory may still hold the new status until the app's
     *  process ends (from memory of the platform, not checked). */
    fun save(context: Context, status: OrinStatus): Boolean {
        val e = prefs(context).edit().clear()
        for ((k, v) in StatusModel.encode(StatusModel.after(load(context).first, status))) e.putString(k, v)
        session(context)?.let { e.putInt(SESSION, it) }
        e.putLong(RECEIVED_MS, SystemClock.elapsedRealtime())
        return e.commit()
    }

    /** How long ago the stored status arrived, in ms on the clock that starts at the device's boot, so it says something of this
     *  session's status only; null when not known. */
    fun ageMs(context: Context): Long? = (prefs(context).all[RECEIVED_MS] as? Long)?.let { SystemClock.elapsedRealtime() - it }

    /** The stored status, judged again by the model (null when there is none or it is not of its form), and the
     *  session it arrived in (null when not known). */
    fun load(context: Context): Pair<OrinStatus?, Int?> {
        val all = prefs(context).all
        val status = StatusModel.decode(all)
        val received = all[SESSION] as? Int
        return Pair(status, if (status == null) null else received)
    }
}
