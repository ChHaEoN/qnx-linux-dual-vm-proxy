package sdv.cockpit

// What the assistant's screen shows and what its Confirm button may write. No Android import, no clock, no I/O. Main
// thread only.

/** The line under the buttons: how the last thing asked went. It never holds the question to confirm. */
sealed class Note {
    /** A fixed text, by its name. */
    enum class Fixed { LOADING, READY, UNAVAILABLE, READING, NOT_UNDERSTOOD, DROPPED, ASK }
    data class Line(val text: Fixed) : Note()
    data class Refused(val why: Refusal) : Note()

    /** What became of the write of [what]: null while it runs, then whether the car took it. */
    data class Write(val what: Pending, val taken: Boolean?) : Note()
}

/**
 * The proposal on the screen and the write that runs are two things, each with its own place. [shown] is the question
 * the screen asks; only that very object can be confirmed, once. The end of a write names its own setting and leaves
 * [shown] alone. One write runs at a time: until it has ended nothing else can be confirmed.
 */
class AssistantState {
    var note: Note = Note.Line(Note.Fixed.LOADING)
        private set
    var shown: Pending? = null
        private set
    private var writing: Pending? = null
    private var question = 0
    private var reading = false

    val canConfirm: Boolean get() = shown != null && writing == null

    fun loaded(ok: Boolean) = say(if (ok) Note.Fixed.READY else Note.Fixed.UNAVAILABLE)

    /** A new sentence is read; its number is what [answered] must bring back. The proposal shown is dropped. */
    fun asked(): Int {
        shown = null
        reading = true
        say(Note.Fixed.READING)
        return ++question
    }

    /** The answer to question [number]; [offer] is null when it was not understood. False, and nothing changes, when
     *  that question is no longer the open one. */
    fun answered(number: Int, offer: Offer?): Boolean {
        if (number != question || !reading) return false
        reading = false
        when (offer) {
            null -> say(Note.Fixed.NOT_UNDERSTOOD)
            is Offer.Refused -> note = Note.Refused(offer.why)
            is Offer.Confirm -> {
                shown = offer.pending
                say(Note.Fixed.ASK)
            }
        }
        return true
    }

    /** Cancel, typing or leaving the screen: the proposal and the open question are gone. A running write is not. */
    fun drop() {
        if (shown == null && !reading) return
        shown = null
        reading = false
        say(Note.Fixed.DROPPED)
    }

    /** Takes [p] to be written when it is the very proposal shown and no write runs; null otherwise. */
    fun confirm(p: Pending): Pending? {
        if (p !== shown || !canConfirm) return null
        shown = null
        return p
    }

    /** What the write model said to a confirmed [p] just before the write: null is a go. */
    fun judged(p: Pending, refusal: Refusal?) {
        if (refusal != null) {
            note = Note.Refused(refusal)
            return
        }
        writing = p
        note = Note.Write(p, null)
    }

    /** The running write has ended. */
    fun written(ok: Boolean) {
        val p = writing ?: return
        writing = null
        note = Note.Write(p, ok)
    }

    private fun say(text: Note.Fixed) {
        note = Note.Line(text)
    }
}
