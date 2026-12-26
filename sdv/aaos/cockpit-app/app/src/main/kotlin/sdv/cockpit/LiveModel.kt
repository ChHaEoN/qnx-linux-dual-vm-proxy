package sdv.cockpit

// The pure half of the Orin's live record: the broadcast's extras in, an accepted record and what the screens show of it
// out. No Android import, no clock, no I/O, so the JVM tests on the PC hold all of it. LiveReceiver feeds it; the main
// screen and the links page show what it returns.

/** The live channel's contract, equal to sdv/cpp/cockpitpush's (tests/test_sdv_cockpitpush.py holds them equal): the
 *  action, the three allowlisted keys and their closed values. The result codes are [StatusChannel]'s. */
object LiveChannel {
    const val ACTION = "sdv.cockpit.action.LIVE"
    const val OVERSPEED = "overspeed"
    const val LIMIT_KMH = "limit_kmh"
    const val CLOUD = "cloud"
    val KEYS: List<String> = listOf(OVERSPEED, LIMIT_KMH, CLOUD)
    val OVERSPEEDS: List<String> = listOf("on", "off", "no-data")
    val CLOUDS: List<String> = listOf("up", "down", "no-data")
    val LIMIT_RE = Regex("[1-9][0-9]{0,2}")
    const val LIMIT_MIN = 5
    const val LIMIT_MAX = 250
}

/** A two-way state as the Orin sent it, NO_DATA when it had none or the record is too old. */
enum class Live { YES, NO, NO_DATA }

/** One accepted record: the limit is null exactly when the warning is NO_DATA. */
data class OrinLive(val overspeed: Live, val limitKmh: Int?, val cloud: Live)

/** Whether the Orin's records keep arriving. */
enum class Heard { RECEIVING, SILENT, NEVER }

/** What the screens show: [orin] whether records keep arriving, [silentS] the last one's age in whole seconds when they
 *  do not, the rest from the last one while it is young enough. */
data class LiveScreen(val orin: Heard, val silentS: Long, val cloud: Live, val overspeed: Live, val limit: String)

object LiveModel {
    /** Design values, each above twice its sender's refresh time (cockpitpush.hpp), so one lost send blanks nothing: how
     *  old a record may be for the Orin's, the cloud's and the limit's lines, and how old one that warns may be. */
    const val LINK_MAX_MS = 25_000L
    const val WARNING_MAX_MS = 15_000L

    /** The record a broadcast's extras carry, or null to refuse it whole (the last record is kept). Only the three keys
     *  are read. The limit comes with a warning state and never without one. */
    fun accept(extras: Map<String, String?>): OrinLive? {
        val overspeed = state(extras[LiveChannel.OVERSPEED], LiveChannel.OVERSPEEDS) ?: return null
        val cloud = state(extras[LiveChannel.CLOUD], LiveChannel.CLOUDS) ?: return null
        if (overspeed == Live.NO_DATA) {
            return if (LiveChannel.LIMIT_KMH in extras) null else OrinLive(overspeed, null, cloud)
        }
        val text = extras[LiveChannel.LIMIT_KMH] ?: return null
        if (!LiveChannel.LIMIT_RE.matches(text)) return null
        val limit = text.toInt()
        if (limit < LiveChannel.LIMIT_MIN || limit > LiveChannel.LIMIT_MAX) return null
        return OrinLive(overspeed, limit, cloud)
    }

    /** What to show of [live], received [ageMs] ago on the device's monotonic clock (null: nothing received), with
     *  the limit in the car's speed unit [speedUnit] ([CockpitModel.speedUnit]). */
    fun screen(live: OrinLive?, ageMs: Long?, speedUnit: Int?): LiveScreen {
        if (live == null || ageMs == null || ageMs < 0) {
            return LiveScreen(Heard.NEVER, 0, Live.NO_DATA, Live.NO_DATA, CockpitModel.NO_DATA)
        }
        if (ageMs > LINK_MAX_MS) {
            return LiveScreen(Heard.SILENT, ageMs / 1000, Live.NO_DATA, Live.NO_DATA, CockpitModel.NO_DATA)
        }
        val old = live.overspeed == Live.YES && ageMs > WARNING_MAX_MS
        val overspeed = if (old) Live.NO_DATA else live.overspeed
        val limit = if (overspeed == Live.NO_DATA) null else live.limitKmh
        val text = limit?.let { CockpitModel.limitText(it, speedUnit) } ?: CockpitModel.NO_DATA
        return LiveScreen(Heard.RECEIVING, 0, live.cloud, overspeed, text)
    }

    private fun state(value: String?, of: List<String>): Live? = when (of.indexOf(value)) {
        0 -> Live.YES
        1 -> Live.NO
        2 -> Live.NO_DATA
        else -> null
    }
}
