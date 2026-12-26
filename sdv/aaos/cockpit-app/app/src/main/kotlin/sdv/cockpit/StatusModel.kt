package sdv.cockpit

// The pure half of the Orin's status on the screen: the broadcast's extras in, an accepted status and its display text
// out. No Android import, no clock, no I/O, so the JVM tests on the PC hold all of it. StatusReceiver feeds it and
// keeps what it accepts; MainActivity shows what it returns.

/** The status channel's contract, equal to sdv/aaos/app_status.py's (tests/test_sdv_aaos_app_status.py holds them
 *  equal): the action, the eight allowlisted keys, and the value rules of the OTA status file, the cockpit agent and the updater's
 *  app-state file. */
object StatusChannel {
    const val ACTION = "sdv.cockpit.action.STATUS"
    const val IMAGE_ID = "image_id"
    const val SCENARIO = "scenario"
    const val RESULT = "result"
    const val COCKPIT_LINK = "cockpit_link"
    const val APP_NAME = "app_name"
    const val APP_STATE = "app_state"
    const val WISH_KEY = "wish_key"
    const val WISH_REASON = "wish_reason"
    val WISH_KEYS: List<String> = listOf(WISH_KEY, WISH_REASON)
    val WISH_REASONS: List<String> = listOf("superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario", "not_standing")
    val APP_KEYS: List<String> = listOf(APP_NAME, APP_STATE)
    val KEYS: List<String> = listOf(IMAGE_ID, SCENARIO, RESULT, COCKPIT_LINK, APP_NAME, APP_STATE, WISH_KEY, WISH_REASON)
    val OTA_KEYS: List<String> = listOf(IMAGE_ID, SCENARIO, RESULT)
    val RESULTS: List<String> = listOf("applied", "rolled-back", "refused")
    val LINKS: List<String> = listOf("up", "down")
    const val RUNNING = "running"
    const val MISSING = "missing"
    const val MISSING_UNTIL_PARKED = "missing-until-parked"
    const val NOT_KNOWN = "not-known"
    val APP_STATES: List<String> = listOf(RUNNING, MISSING, MISSING_UNTIL_PARKED, NOT_KNOWN)
    val APP_NAME_RE = Regex("(?=.{1,32}\\z)[a-z][a-z0-9]*(-[a-z][a-z0-9]*)*")
    val IMAGE_ID_RE = Regex("sha256:[0-9a-f]{64}")
    val SCENARIO_RE = Regex("[a-z0-9][a-z0-9-]{0,47}")

    /** The receiver's result codes, which `am broadcast` prints and the sender reads (app_status.py's TAKEN and
     *  REFUSED): taken only once the status is kept; refused when the receiver ran and did not keep it. */
    const val TAKEN = 1
    const val REFUSED = 2
}

/** The OTA part of a status: the image id and the scenario are null when the Orin's status file holds null. */
data class OtaStatus(val imageId: String?, val scenario: String?, val result: String)

/** The updater's app and whether it runs; the name is null, with not-known only, when the updater has left no word. */
data class AppStatus(val name: String?, val state: String)

/** The last wish from the cloud that the car refused: the setting's key and one of [StatusChannel.WISH_REASONS]. */
data class WishRefusal(val key: String, val reason: String)

/** One accepted status: each part null when the Orin sent none (it had no such file). */
data class OrinStatus(val ota: OtaStatus?, val link: String?, val app: AppStatus? = null, val wish: WishRefusal? = null)

/** The status's age in sessions, a session being one boot of the device: a label, never a count or a time. */
enum class StatusAge { THIS_SESSION, EARLIER_SESSION, UNKNOWN, NONE }

/** What the screen shows of the status: each value as sent but the image id, shortened to fit (see
 *  [StatusModel.shownImage]); [StatusModel.NONE] for a null, NO DATA for a part not sent. */
data class StatusScreen(
    val imageId: String,
    val scenario: String,
    val result: String,
    val link: String,
    val age: StatusAge,
)

object StatusModel {
    /** In place of the status file's null image id or scenario: no value of either token form, nor NO DATA. */
    const val NONE = "(none)"

    /** How many hex digits of the image id the screen shows after `sha256:`, then `...`: a design value, so that the
     *  row fits the Pi 5's display on one line. */
    const val IMAGE_SHOWN_HEX = 12

    /** How long after its last arrival a refused wish is shown at most: a design value, the cockpit agent's REFUSAL_SHOWN_S. */
    const val WISH_SHOWN_MAX_MS = 600_000L

    private const val VALUE = "v"
    private const val NULL = "n"

    /** The extras as texts and nulls for [accept], or null to refuse the broadcast: a value of another type refuses it, but in a key
     *  of the refused wish it is left out, as that part refuses nothing. */
    fun texts(extras: Map<String, Any?>): Map<String, String?>? {
        val out = HashMap<String, String?>()
        for ((k, v) in extras) {
            if (v == null || v is String) out[k] = v as String?
            else if (k !in StatusChannel.WISH_KEYS) return null
        }
        return out
    }

    /** The status a broadcast's extras carry, or null to refuse it whole (the last status is kept). Only the eight
     *  allowlisted keys are read; every other key is dropped unshown. The OTA part needs all three of its keys, each by
     *  its rule; the link is `up` or `down`; the app part needs both of its keys; a broadcast with no part is refused.
     *  The refused wish is only information: one off its rule is left out and refuses nothing. */
    fun accept(extras: Map<String, String?>): OrinStatus? {
        val taken = extras.filterKeys { it in StatusChannel.KEYS }
        val otaKeys = StatusChannel.OTA_KEYS.filter { it in taken }
        var ota: OtaStatus? = null
        if (otaKeys.isNotEmpty()) {
            if (otaKeys.size != StatusChannel.OTA_KEYS.size) return null
            val image = taken[StatusChannel.IMAGE_ID]
            val scenario = taken[StatusChannel.SCENARIO]
            val result = taken[StatusChannel.RESULT]
            if (image != null && !StatusChannel.IMAGE_ID_RE.matches(image)) return null
            if (scenario != null && !StatusChannel.SCENARIO_RE.matches(scenario)) return null
            if (result == null || result !in StatusChannel.RESULTS) return null
            ota = OtaStatus(image, scenario, result)
        }
        var link: String? = null
        if (StatusChannel.COCKPIT_LINK in taken) {
            link = taken[StatusChannel.COCKPIT_LINK]
            if (link == null || link !in StatusChannel.LINKS) return null
        }
        var app: AppStatus? = null
        if (StatusChannel.APP_KEYS.any { it in taken }) {
            val name = taken[StatusChannel.APP_NAME]
            val state = taken[StatusChannel.APP_STATE]
            if (state == null || state !in StatusChannel.APP_STATES || StatusChannel.APP_KEYS.any { it !in taken }) return null
            if (if (name == null) state != StatusChannel.NOT_KNOWN else !StatusChannel.APP_NAME_RE.matches(name)) return null
            app = AppStatus(name, state)
        }
        val key = taken[StatusChannel.WISH_KEY]
        val reason = taken[StatusChannel.WISH_REASON]
        val wish = if (key != null && CockpitTable.BY_KEY[key]?.settable == true && reason != null && reason in StatusChannel.WISH_REASONS) {
            WishRefusal(key, reason)
        } else {
            null
        }
        if (ota == null && link == null && app == null && wish == null) return null
        return OrinStatus(ota, link, app, wish)
    }

    /** [new] as it is kept after [old]: an app once named stays named, and a send with no word on it makes its state not known.
     *  With none ever named, none is expected and none is kept. */
    fun after(old: OrinStatus?, new: OrinStatus): OrinStatus {
        val name = new.app?.name ?: old?.app?.name
        return OrinStatus(new.ota, new.link, name?.let { AppStatus(it, new.app?.state ?: StatusChannel.NOT_KNOWN) }, new.wish)
    }

    /** The refused wish to show, null for none: only one of this session that arrived at most [WISH_SHOWN_MAX_MS] ago ([ageMs], null when
     *  not known), and only while the vehicle's computer is heard, so an old refusal is never shown as a new one. */
    fun refusal(status: OrinStatus?, age: StatusAge, ageMs: Long?, orin: Heard): WishRefusal? =
        status?.wish?.takeIf { age == StatusAge.THIS_SESSION && orin == Heard.RECEIVING && ageMs != null && ageMs in 0..WISH_SHOWN_MAX_MS }

    /** The app the main screen names, with its state; null when there is nothing to say: none is known of, or it runs. While the
     *  vehicle's computer is not heard, every word it gave is old, and the state is not known. */
    fun appNotice(app: AppStatus?, orin: Heard): AppStatus? = when {
        app == null -> null
        orin != Heard.RECEIVING -> AppStatus(app.name, StatusChannel.NOT_KNOWN)
        app.state == StatusChannel.RUNNING -> null
        else -> app
    }

    /** What the driver reads for an app's name. */
    fun appWords(name: String): String = APP_WORDS[name] ?: name.replace('-', ' ').replaceFirstChar { it.uppercaseChar() }

    private val APP_WORDS = mapOf("hard-brake-hazard" to "Hazard warning at hard braking", "overspeed-warning" to "Speed warning")

    /** The status as the store keeps it: each key sent, "v" and its value, or "n" for a null. */
    fun encode(s: OrinStatus): Map<String, String> {
        val out = LinkedHashMap<String, String>()
        s.ota?.let {
            out[StatusChannel.IMAGE_ID] = it.imageId?.let { v -> VALUE + v } ?: NULL
            out[StatusChannel.SCENARIO] = it.scenario?.let { v -> VALUE + v } ?: NULL
            out[StatusChannel.RESULT] = VALUE + it.result
        }
        s.link?.let { out[StatusChannel.COCKPIT_LINK] = VALUE + it }
        s.app?.let {
            out[StatusChannel.APP_NAME] = it.name?.let { v -> VALUE + v } ?: NULL
            out[StatusChannel.APP_STATE] = VALUE + it.state
        }
        s.wish?.let {
            out[StatusChannel.WISH_KEY] = VALUE + it.key
            out[StatusChannel.WISH_REASON] = VALUE + it.reason
        }
        return out
    }

    /** A stored status back, judged again by [accept]; null when the store holds nothing of its form. */
    fun decode(stored: Map<String, *>): OrinStatus? {
        val extras = HashMap<String, String?>()
        for (k in StatusChannel.KEYS) {
            if (k !in stored) continue
            val s = stored[k] as? String ?: return null
            extras[k] = when {
                s == NULL -> null
                s.startsWith(VALUE) -> s.substring(VALUE.length)
                else -> return null
            }
        }
        return accept(extras)
    }

    /** The age of a status received in session [received], seen in session [current]; either null when not known. */
    fun age(status: OrinStatus?, received: Int?, current: Int?): StatusAge = when {
        status == null -> StatusAge.NONE
        received == null || current == null -> StatusAge.UNKNOWN
        received == current -> StatusAge.THIS_SESSION
        else -> StatusAge.EARLIER_SESSION
    }

    /** An accepted image id as the screen shows it: `sha256:`, its first [IMAGE_SHOWN_HEX] hex digits, `...`. */
    fun shownImage(id: String): String = id.substring(0, IMAGE_PREFIX.length + IMAGE_SHOWN_HEX) + "..."

    private const val IMAGE_PREFIX = "sha256:"

    /** The link is the car's state now, so it is shown only while the vehicle's computer is heard; the rest says what was done last. */
    fun screen(status: OrinStatus?, received: Int?, current: Int?, orin: Heard): StatusScreen {
        val ota = status?.ota
        return StatusScreen(
            imageId = if (ota == null) CockpitModel.NO_DATA else ota.imageId?.let { shownImage(it) } ?: NONE,
            scenario = if (ota == null) CockpitModel.NO_DATA else ota.scenario ?: NONE,
            result = ota?.result ?: CockpitModel.NO_DATA,
            link = status?.link?.takeIf { orin == Heard.RECEIVING } ?: CockpitModel.NO_DATA,
            age = age(status, received, current),
        )
    }
}
