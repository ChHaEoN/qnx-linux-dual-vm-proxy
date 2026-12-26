package sdv.cockpit

import java.util.Base64

// The pure half of the update page: the record sdv-cockpit-push sends in, an accepted update and the answer to it out. No
// Android import, no clock, no I/O, so the JVM tests on the PC hold all of it. UpdateReceiver feeds it, UpdateActivity
// shows it.

/** The update channel's contract, equal to sdv/cpp/cockpitpush's (tests/test_sdv_cockpitpush.py holds them equal). The one
 *  extra is "key=value" lines as base64url; each text is ota-lite's, from the signed release statement. */
object UpdateChannel {
    const val ACTION = "sdv.cockpit.action.UPDATE"
    const val UPDATE = "update"
    const val NONCE = "nonce"
    const val MAX_CHARS = 11_000
    const val TEXT_MAX = 200
    const val LIST_MAX = 4
    val STATES: List<String> = listOf("offered", "waiting", "running", "applied", "rolled-back", "refused", "failed")
    val KINDS: List<String> = listOf("recall", "safety", "security", "function")
    val SINGLE: List<String> = listOf(
        "state", "step", "ask", "statement", "app", "version", "confirm", "kind", "purpose", "minutes", "manual",
        "function",
    )
    val LISTS: List<String> = listOf("change", "unavailable", "instruction")
}

/** What the user has said to an offer: SHOWN is the page itself, once it was on the screen. */
enum class Answer(val word: String) { NONE("none"), SHOWN("shown"), YES("yes"), NO("no") }

/** What the main screen says of an update by itself. */
enum class Notice { RUNNING, UNKNOWN, FAILED }

/** One accepted update as ota-lite describes it. [ask] tells one offer from the next. */
data class OrinUpdate(
    val state: String,
    val step: String?,
    val ask: Long,
    val statement: String,
    val app: String,
    val version: String,
    val confirm: Boolean,
    val kind: String,
    val purpose: String,
    val changes: List<String>,
    val minutes: Int,
    val unavailable: List<String>,
    val instructions: List<String>,
    val manual: String?,
    val function: String?,
) {
    /** Names the offer an answer belongs to. */
    val offer: String get() = "$ask $statement"
}

object UpdateModel {
    private const val NAME_MAX = 40
    private val STATEMENT_RE = Regex("sha256:[0-9a-f]{64}")
    private val NUMBER_RE = Regex("0|[1-9][0-9]{0,17}")
    private val NONCE_RE = Regex("[0-9a-f]{32}")
    private val TEXT_RE = Regex("[ -~]{1,${UpdateChannel.TEXT_MAX}}")

    /** The lines an extra carries, or null when it is no base64url of ASCII within its bound. */
    fun decode(extra: String?): String? {
        if (extra == null || extra.length > UpdateChannel.MAX_CHARS) return null
        val bytes = try {
            Base64.getUrlDecoder().decode(extra)
        } catch (e: IllegalArgumentException) {
            return null
        }
        return if (bytes.all { it in 10..126 }) String(bytes, Charsets.US_ASCII) else null
    }

    /** The lines as the preferences keep them: without the last line end, after which Android's file would add blanks. */
    fun toKeep(lines: String): String = lines.trimEnd()

    fun kept(stored: String?): OrinUpdate? = accept(stored?.let { it.trimEnd() + "\n" })

    /** Whether the lines say that there is no update: the kept one goes. */
    fun isNone(lines: String): Boolean = lines == "state=none\n"

    /** The update the lines carry, or null to refuse them whole (the last one is kept). An unknown key refuses. */
    fun accept(lines: String?): OrinUpdate? {
        if (lines == null || !lines.endsWith("\n")) return null
        val one = HashMap<String, String>()
        val many = UpdateChannel.LISTS.associateWith { ArrayList<String>() }
        for (line in lines.dropLast(1).split("\n")) {
            val key = line.substringBefore("=", "")
            val value = line.substringAfter("=", "")
            if (!TEXT_RE.matches(value)) return null
            when (key) {
                in UpdateChannel.SINGLE -> if (one.put(key, value) != null) return null
                in UpdateChannel.LISTS -> many.getValue(key).add(value)
                else -> return null
            }
        }
        if (many.values.any { it.size > UpdateChannel.LIST_MAX }) return null
        val ask = one["ask"]?.takeIf(NUMBER_RE::matches)?.toLong() ?: return null
        val minutes = one["minutes"]?.takeIf(NUMBER_RE::matches)?.toLong()?.takeIf { it in 1..600 } ?: return null
        return OrinUpdate(
            state = one["state"]?.takeIf { it in UpdateChannel.STATES } ?: return null,
            step = one["step"],
            ask = ask,
            statement = one["statement"]?.takeIf(STATEMENT_RE::matches) ?: return null,
            app = one["app"] ?: return null,
            version = one["version"] ?: return null,
            confirm = when (one["confirm"]) {
                "yes" -> true
                "no" -> false
                else -> return null
            },
            kind = one["kind"]?.takeIf { it in UpdateChannel.KINDS } ?: return null,
            purpose = one["purpose"] ?: return null,
            changes = many.getValue("change").ifEmpty { return null },
            minutes = minutes.toInt(),
            unavailable = many.getValue("unavailable"),
            instructions = many.getValue("instruction").ifEmpty { return null },
            manual = one["manual"],
            function = one["function"],
        )
    }

    /** What the receiver answers: the offer, the call's [nonce] and the user's word. A sender from before the nonce gave none
     *  and is answered as it expects; null for a nonce of another form. */
    fun reply(update: OrinUpdate, nonce: String?, answer: Answer): String? = when {
        nonce == null -> "${update.offer} ${answer.word}"
        NONCE_RE.matches(nonce) -> "${update.offer} $nonce ${answer.word}"
        else -> null
    }

    /** The kept answer when it was given to this offer, else none. */
    fun answerTo(update: OrinUpdate, offer: String?, word: String?): Answer =
        if (offer == update.offer) Answer.entries.firstOrNull { it.word == word } ?: Answer.NONE else Answer.NONE

    /** Whether the user is asked for a yes or a no. */
    fun asks(update: OrinUpdate, answer: Answer): Boolean =
        update.state == "offered" && update.confirm && answer != Answer.YES && answer != Answer.NO

    /** Whether the offer waits for the user: to answer it, or to read it. */
    fun open(update: OrinUpdate, answer: Answer): Boolean =
        update.state == "offered" && (asks(update, answer) || answer == Answer.NONE)

    /** Whether the update is still to come or runs: only then do its time, what does not work meanwhile and its
     *  instructions hold. After its end, a no, or an Orin that fell silent, "do not drive until it is installed" would
     *  stand for ever. */
    fun ahead(update: OrinUpdate, answer: Answer, heard: Heard): Boolean =
        update.state in listOf("offered", "waiting", "running") && answer != Answer.NO &&
            notice(update, heard) != Notice.UNKNOWN

    /** Whether the reasons for the update and its changes are shown: not once it has failed, when only what to do now is. */
    fun explained(update: OrinUpdate): Boolean = update.state != "failed"

    /** Whether the page shows another text than before, so that it starts at its top. */
    fun turned(before: OrinUpdate?, now: OrinUpdate?): Boolean = before?.offer != now?.offer || before?.state != now?.state

    /** Whether the end of a text [length] high is on the screen: a window [height] high stands [top] into it. */
    fun endInSight(top: Int, height: Int, length: Int): Boolean = height > 0 && length > 0 && top + height >= length

    /** Whether a yes is taken: when the car says that a screen may be answered, and the end of this offer's text has been on
     *  the screen ([readOffer]: the last offer it was so for). A no needs no reading. */
    fun mayInstall(update: OrinUpdate?, readOffer: String?, required: Boolean?): Boolean =
        CockpitModel.mayWrite(required) && update != null && readOffer == update.offer

    /** The line on the main screen, in every driving state; it goes with the state. The last record is kept, so an update
     *  "runs" only while the Orin's live records arrive; without them its state is not known. A failure stays one. */
    fun notice(update: OrinUpdate, heard: Heard): Notice? = when (update.state) {
        "running" -> if (heard == Heard.RECEIVING) Notice.RUNNING else Notice.UNKNOWN
        "failed" -> Notice.FAILED
        else -> null
    }

    /** What does not work, as the release names the function, else the software's name; short enough to leave the rest of the
     *  line on the screen. */
    fun shortName(update: OrinUpdate): String =
        (update.function ?: update.app).let { if (it.length <= NAME_MAX) it else it.take(NAME_MAX - 3) + "..." }

    /** The answer after the page was on the screen: seeing it takes back no yes and no no. */
    fun afterShown(update: OrinUpdate, answer: Answer): Answer =
        if (update.state == "offered" && answer == Answer.NONE) Answer.SHOWN else answer
}
