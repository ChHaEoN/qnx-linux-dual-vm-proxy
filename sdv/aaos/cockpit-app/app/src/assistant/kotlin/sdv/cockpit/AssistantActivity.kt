package sdv.cockpit

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.util.Log
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import sdv.cockpit.assistant.Answer
import sdv.cockpit.assistant.Embedder
import sdv.cockpit.assistant.Head
import sdv.cockpit.assistant.Interpreter
import sdv.cockpit.assistant.ModelFile
import sdv.cockpit.assistant.R as AR

/**
 * The assistant's screen: a sentence typed or picked from the list, read by the model on this device, then what it would
 * set, for the user to confirm. The question has a line of its own, and Confirm is bound to the proposal in it: a write
 * that ends meanwhile changes only the status line, which names its own setting. Only the Confirm button writes, once,
 * through WriteModel and CarWriter as a tap on the settings screen does. Typing, a new sentence, Cancel or leaving the
 * screen drops the proposal ([AssistantState]). The keyboard is asked not to learn from what is typed. The
 * model file is read from the app's own files directory; without it, or with another file, the screen says the assistant
 * is not available. Nothing is sent anywhere: the app has no network permission. The screen closes itself as soon as the
 * car requires a distraction optimised one, and when the car's state is not known for a short time; until it is known a
 * confirmed proposal is not written. It drops a tap made while another window covers it.
 */
class AssistantActivity : Activity() {

    private val main = Handler(Looper.getMainLooper())
    private lateinit var worker: ExecutorService
    private lateinit var reader: CarReader
    private lateinit var writer: CarWriter
    private lateinit var input: EditText
    private lateinit var proposal: TextView
    private lateinit var status: TextView
    private lateinit var ask: Button
    private lateinit var confirm: Button
    private lateinit var cancel: Button
    private lateinit var examples: LinearLayout
    private var readings: Map<PropKey, Reading> = emptyMap()
    private val state = AssistantState()

    /** Touched on the worker only. */
    private var embedder: Embedder? = null
    private var interpreter: Interpreter? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(content())
        reader = CarReader(this) { r -> readings = r }
        reader.onLocked = { finish() }
        writer = CarWriter({ reader.propertyManagerToWrite }) { ok ->
            state.written(ok)
            if (!isDestroyed) show()
        }
        worker = Executors.newSingleThreadExecutor()
        ready(false)
        show()
        worker.execute {
            val ok = load()
            main.post {
                if (!isDestroyed) {
                    ready(ok)
                    state.loaded(ok)
                    show()
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        reader.start()
    }

    override fun onStop() {
        drop()
        reader.stop()
        super.onStop()
    }

    override fun onDestroy() {
        writer.close()
        worker.execute { embedder?.close() }
        worker.shutdown()
        super.onDestroy()
    }

    private fun load(): Boolean = try {
        val model = File(filesDir, ModelFile.NAME)
        if (ModelFile.isPinned(model)) {
            val e = Embedder(model, THREADS)
            embedder = e
            interpreter = Interpreter(Head.load(), e::embed)
        }
        interpreter != null
    } catch (e: Throwable) {        // a native library that does not load is an Error, and only the assistant's concern
        Log.w(TAG, "the model did not load", e)
        false
    }

    private fun askModel(text: String) {
        val mine = state.asked()
        show()
        worker.execute {
            val answer = try {
                interpreter?.read(text)
            } catch (e: Exception) {
                Log.w(TAG, "the model gave no answer", e)
                null
            }
            main.post {
                if (!isDestroyed) {
                    val o = (answer as? Answer.Proposal)?.let { AssistantModel.offer(it, readings, reader.grids) }
                    if (state.answered(mine, o)) show()
                }
            }
        }
    }

    private fun drop() {
        state.drop()
        show()
    }

    /** Puts the state on the screen. Confirm is given the proposal whose text it stands under, and no other. */
    private fun show() {
        val p = state.shown
        proposal.text = if (p == null) "" else getString(AR.string.assistant_confirm, label(p), AssistantModel.valueText(p))
        confirm.setOnClickListener(if (p == null) null else View.OnClickListener { confirmed(p) })
        confirm.isEnabled = state.canConfirm
        cancel.isEnabled = p != null
        status.text = when (val n = state.note) {
            is Note.Line -> getString(LINES.getValue(n.text))
            is Note.Refused -> getString(RefusalText.of(n.why))
            is Note.Write -> getString(
                when (n.taken) {
                    null -> AR.string.assistant_writing
                    true -> AR.string.assistant_taken
                    false -> AR.string.assistant_failed
                },
                label(n.what), AssistantModel.valueText(n.what),
            )
        }
    }

    private fun label(p: Pending): String = getString(LABELS.getValue(p.key))

    /** The one route to a write, run only from the Confirm button's tap. */
    private fun confirmed(shown: Pending) {
        val p = state.confirm(shown) ?: return
        when (val r = AssistantModel.confirmed(p, reader.grids)) {
            is WriteResult.Set -> {
                state.judged(p, null)
                writer.write(r)
            }
            is WriteResult.Refused -> state.judged(p, r.why)
        }
        show()
    }

    private fun ready(on: Boolean) {
        ask.isEnabled = on
        for (i in 0 until examples.childCount) examples.getChildAt(i).isEnabled = on
    }

    private fun content(): ScrollView {
        input = EditText(this)
        input.setHint(AR.string.assistant_hint)
        input.setSingleLine()
        input.imeOptions = input.imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
        input.addTextChangedListener(object : TextWatcher {
            private var last = ""
            override fun beforeTextChanged(s: CharSequence, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(s: Editable) {
                if (s.toString() != last) {
                    last = s.toString()
                    drop()
                }
            }
        })
        input.setTextColor(getColor(R.color.text))
        input.setHintTextColor(getColor(R.color.label))
        proposal = line(R.color.marking)
        status = line(R.color.text)
        ask = button(getString(AR.string.assistant_ask))
        ask.setOnClickListener { askModel(input.text.toString()) }
        confirm = button(getString(AR.string.assistant_yes))
        cancel = button(getString(AR.string.assistant_no))
        cancel.setOnClickListener { drop() }
        examples = column()
        for (text in resources.getStringArray(AR.array.assistant_examples)) {
            val b = button(text)
            b.setOnClickListener { askModel(text) }
            examples.addView(b)
        }
        val buttons = LinearLayout(this)
        for (b in listOf(ask, confirm, cancel)) buttons.addView(b)
        val all = column()
        for (v in listOf(input, proposal, buttons, status, examples)) all.addView(v)
        all.setPadding(PADDING, PADDING, PADDING, PADDING)
        val scroll = ScrollView(this)
        scroll.setBackgroundColor(getColor(R.color.background))
        scroll.fitsSystemWindows = true
        scroll.filterTouchesWhenObscured = true
        scroll.addView(all)
        return scroll
    }

    private fun line(color: Int): TextView {
        val v = TextView(this)
        v.setTextColor(getColor(color))
        v.textSize = TEXT_SP
        return v
    }

    private fun column(): LinearLayout {
        val c = LinearLayout(this)
        c.orientation = LinearLayout.VERTICAL
        return c
    }

    private fun button(text: String): Button {
        val b = Button(this)
        b.text = text
        b.textSize = TEXT_SP
        b.isAllCaps = false
        return b
    }

    private companion object {
        const val TAG = "SdvAssistant"
        const val TEXT_SP = 24f
        const val PADDING = 24
        const val THREADS = 2

        val LINES: Map<Note.Fixed, Int> = mapOf(
            Note.Fixed.LOADING to AR.string.assistant_loading,
            Note.Fixed.READY to AR.string.assistant_ready,
            Note.Fixed.UNAVAILABLE to AR.string.assistant_unavailable,
            Note.Fixed.READING to AR.string.assistant_reading,
            Note.Fixed.NOT_UNDERSTOOD to AR.string.assistant_not_understood,
            Note.Fixed.DROPPED to AR.string.assistant_dropped,
            Note.Fixed.ASK to AR.string.assistant_check,
        )

        /** Each key a proposal can name and the settings screen's label for it. */
        val LABELS: Map<String, Int> = mapOf(
            "0x1140050e" to R.string.temperature_units,
            "0x11400600" to R.string.distance_units,
            "0x11400601" to R.string.fuel_volume_units,
            "0x11400602" to R.string.tire_pressure_units,
            "0x11400603" to R.string.ev_battery_units,
            "0x11200604" to R.string.fuel_consumption_units,
            "0x15600503:0x1" to R.string.temperature_row1_left,
            "0x15600503:0x4" to R.string.temperature_row1_right,
        )
    }
}

/** The settings screen's text for each refusal. */
private object RefusalText {
    fun of(why: Refusal): Int = when (why) {
        Refusal.FORBIDDEN -> R.string.refused_forbidden
        Refusal.NOT_SETTABLE -> R.string.refused_not_settable
        Refusal.WRONG_KIND -> R.string.refused_wrong_kind
        Refusal.NOT_ALLOWED -> R.string.refused_not_allowed
        Refusal.NOT_FINITE -> R.string.refused_not_finite
        Refusal.OFF_GRID -> R.string.refused_off_grid
        Refusal.NO_VALUE -> R.string.refused_no_value
        Refusal.NO_RANGE -> R.string.refused_no_range
    }
}
