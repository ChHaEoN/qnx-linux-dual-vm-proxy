package sdv.cockpit.assistant

// The assistant's rules around the model: a text in, one command with its number or "not understood" out. No Android
// import, no clock, no I/O. It names no vehicle property: AssistantModel in the app turns a command into a cockpit table
// key, and WriteModel decides whether that is written.

/** What the head can answer. SPEED_UNIT is known so that a request for it gets the table's refusal, not a guess. */
enum class Command {
    TEMP_UNIT_C, TEMP_UNIT_F, DISTANCE_KM, DISTANCE_MI, FUEL_L, FUEL_GAL, TIRE_KPA, TIRE_PSI, TIRE_BAR,
    EV_WH, EV_AH, EV_KWH, CONSUMPTION_DIST_VOL, CONSUMPTION_VOL_DIST, SPEED_UNIT,
    LEFT_UP, LEFT_DOWN, LEFT_SET, RIGHT_UP, RIGHT_DOWN, RIGHT_SET;

    /** Whether the command is a set point with a value, so its text must hold one number. */
    val takesNumber: Boolean get() = this == LEFT_SET || this == RIGHT_SET
}

/** The answer to a text: a proposal, which writes nothing by itself, or not understood. */
sealed class Answer {
    /** [celsius] is the number read from the text for LEFT_SET and RIGHT_SET, null for every other command. */
    data class Proposal(val command: Command, val celsius: Float?) : Answer()
    object NotUnderstood : Answer()
}

/** The number rule: plain text matching, never the model. */
object Numbers {
    private val DIGIT = Regex("\\p{N}")
    private const val NO_WORD_BEFORE = "(?<![\\p{L}\\p{N}_.,\u2212\u2013-])"
    private const val NO_WORD_AFTER = "(?![\\p{L}\\p{N}_]|[.,]\\p{N})"
    private val NUMBER = Regex("$NO_WORD_BEFORE([0-9]{1,2})(?:[.,]([0-9]))?$NO_WORD_AFTER")
    private val NOT_CELSIUS = Regex("fahrenheit|minus|[\u00b0\\p{N}]\\s*f(?!\\p{L})", RegexOption.IGNORE_CASE)
    private val PER_HUNDRED = Regex("${NO_WORD_BEFORE}100$NO_WORD_AFTER")

    fun any(text: String): Boolean = DIGIT.containsMatchIn(text)

    /** The text's one number in Celsius, a point or a comma before its one decimal; null for none, for more than one,
     *  for a negative one, for any other digit in the text, or when the text says Fahrenheit. */
    fun celsius(text: String): Float? {
        if (NOT_CELSIUS.containsMatchIn(text)) return null
        val m = NUMBER.findAll(text).singleOrNull() ?: return null
        if (any(text.removeRange(m.range))) return null
        return "${m.groupValues[1]}.${m.groupValues[2].ifEmpty { "0" }}".toFloat()
    }

    /** Whether the digits in [text] are none but the 100 of "litres per 100 km". */
    fun onlyPerHundred(text: String): Boolean = !any(PER_HUNDRED.replaceFirst(text, " "))
}

/** Reads a text with [embed] (the model on the device) and [head] (the linear head trained for it); the text's own words
 *  must then all be the command's ([Evidence]) and its number fit it ([Numbers]). */
class Interpreter(private val head: Head, private val embed: (String) -> FloatArray) {

    fun read(text: String): Answer {
        val t = text.trim()
        if (t.isEmpty() || t.length > MAX_CHARS) return Answer.NotUnderstood
        return judge(head.command(embed(t)) ?: return Answer.NotUnderstood, t)
    }

    companion object {
        /** Longer than any phrase of the lists; a longer text is not a command. */
        const val MAX_CHARS = 120

        /** What becomes of the model's [command] for [text] by the rules alone. */
        fun judge(command: Command, text: String): Answer {
            if (!Evidence.supports(command, text)) return Answer.NotUnderstood
            if (command.takesNumber) {
                return Answer.Proposal(command, Numbers.celsius(text) ?: return Answer.NotUnderstood)
            }
            val digitsFit = if (command == Command.CONSUMPTION_VOL_DIST) Numbers.onlyPerHundred(text) else !Numbers.any(text)
            return if (digitsFit) Answer.Proposal(command, null) else Answer.NotUnderstood
        }
    }
}
