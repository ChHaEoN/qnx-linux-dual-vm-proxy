package sdv.cockpit

import android.app.Application
import android.os.SystemClock
import java.io.File

/**
 * Keeps the cockpit's fault record (FaultRecord.kt) in the app's own files, which outlive a restart of the board. What it sees: the app
 * itself ending by an error, and the Orin's live record falling silent. Read it with
 * `cat /data/user/<user>/sdv.cockpit/files/faults/faults.1.jsonl .../faults.jsonl` as root over adb.
 */
class FaultKeeper : Application() {
    override fun onCreate() {
        super.onCreate()
        record = FaultRecord(File(filesDir, "faults"))
        boot = "%08x".format(StatusStore.session(this) ?: 0)
        val before = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            try {
                note("cockpit-app", "ended")
            } finally {
                before?.uncaughtException(thread, error)
            }
        }
    }

    companion object {
        private var record: FaultRecord? = null
        private var boot = "00000000"

        fun note(part: String, code: String) {
            record?.add(part, code, FaultTime(System.currentTimeMillis(), SystemClock.elapsedRealtime(), boot))
        }
    }
}
