package sdv.cockpit

import android.app.Activity
import android.content.SharedPreferences
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * The update page: what ota-lite says of the update that is offered, runs or has ended, from its signed release statement:
 * purpose, changes, how long, what does not work meanwhile and what the user has to do. When the Orin asks for a yes, two
 * buttons give it or refuse, the yes only once the end of the text has been on the screen; the Orin reads the answer at its
 * next broadcast. A yes is no authority: ota-lite checks the signature and its conditions after it. Text to read and a decision, so it is not marked distraction optimised and
 * closes itself once the car requires a screen that is or its state stays unknown, as [SettingsActivity] does.
 */
class UpdateActivity : Activity() {

    private lateinit var reader: CarReader
    private lateinit var title: TextView
    private lateinit var scroll: ScrollView
    private lateinit var body: LinearLayout
    private lateinit var more: TextView
    private lateinit var yes: Button
    private lateinit var no: Button
    private var update: OrinUpdate? = null
    private var resumed = false
    private var readOffer: String? = null
    private var notice: Notice? = null
    private val tick = object : Runnable {
        override fun run() {
            showHeard()
            title.postDelayed(this, TICK_MS)
        }
    }
    private val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> show() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_update)
        title = findViewById(R.id.update_title)
        scroll = findViewById(R.id.update_scroll)
        body = findViewById(R.id.update_body)
        more = findViewById(R.id.update_more)
        // posted: while the listener runs, the layout still counts as requested
        body.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> body.post { look() } }
        scroll.setOnScrollChangeListener { _, _, _, _, _ -> look() }
        yes = findViewById(R.id.update_yes)
        no = findViewById(R.id.update_no)
        yes.setOnClickListener { answer(Answer.YES) }
        no.setOnClickListener { answer(Answer.NO) }
        findViewById<Button>(R.id.close_update).setOnClickListener { finish() }
        reader = CarReader(this) { }
        reader.onRestricted = { mayAnswer(it) }
        reader.onLocked = { finish() }
        mayAnswer(null)
    }

    override fun onStart() {
        super.onStart()
        reader.start()
        UpdateStore.prefs(this).registerOnSharedPreferenceChangeListener(listener)
        show()
        tick.run()
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        show()
    }

    override fun onPause() {
        resumed = false
        super.onPause()
    }

    override fun onStop() {
        title.removeCallbacks(tick)
        UpdateStore.prefs(this).unregisterOnSharedPreferenceChangeListener(listener)
        reader.stop()
        super.onStop()
    }

    /** The buttons work only while the car says that no optimised screen is required, as a write does. */
    private fun mayAnswer(required: Boolean?) {
        yes.isEnabled = UpdateModel.mayInstall(update, readOffer, required)
        no.isEnabled = CockpitModel.mayWrite(required)
    }

    /** The one way to an answer of the user's, run only from a button's tap. It goes to the offer that is on the screen. */
    private fun answer(a: Answer) {
        val u = update ?: return
        if (!CockpitModel.mayWrite(reader.restricted)) return
        if (a == Answer.YES && !UpdateModel.mayInstall(u, readOffer, reader.restricted)) return
        if (UpdateStore.load(this)?.offer != u.offer || !UpdateModel.asks(u, UpdateStore.answer(this, u))) return
        UpdateStore.keep(this, u, a)
        show()
    }

    /** After each layout and each scroll: the text as it now stands on the screen. Its start is there when it is laid out, for
     *  another text begins at its top; so only here does an offer count as shown. */
    private fun look() {
        val u = update
        if (u == null || !resumed || body.isLayoutRequested) return
        val end = UpdateModel.endInSight(scroll.scrollY, scroll.height, body.height)
        more.visibility = if (end) View.INVISIBLE else View.VISIBLE
        if (end) readOffer = u.offer
        mayAnswer(reader.restricted)
        val said = UpdateStore.answer(this, u)
        val after = UpdateModel.afterShown(u, said)
        if (after != said) UpdateStore.keep(this, u, after)
    }

    private fun show() {
        val u = UpdateStore.load(this)
        if (UpdateModel.turned(update, u)) scroll.scrollTo(0, 0)
        update = u
        mayAnswer(reader.restricted)
        more.visibility = View.INVISIBLE
        body.removeAllViews()
        if (u == null) {
            title.setText(R.string.update_none)
            yes.visibility = View.GONE
            no.visibility = View.GONE
            return
        }
        val said = UpdateStore.answer(this, u)
        val live = LiveStore.screen(null)
        notice = UpdateModel.notice(u, live.orin)
        title.text = if (notice == Notice.UNKNOWN) updateUnknown(this, live) else getString(titleOf(u, said))
        section(R.string.update_what, listOfNotNull(u.function, u.app, getString(R.string.update_version, u.version), getString(KINDS.getValue(u.kind))))
        if (UpdateModel.explained(u)) {
            section(R.string.update_purpose, listOf(u.purpose))
            section(R.string.update_changes, u.changes)
        }
        if (UpdateModel.ahead(u, said, live.orin)) {
            section(R.string.update_time, listOf(resources.getQuantityString(R.plurals.update_minutes, u.minutes, u.minutes)))
            section(R.string.update_unavailable, u.unavailable.ifEmpty { listOf(getString(R.string.update_unavailable_none)) })
            section(R.string.update_instructions, u.instructions)
        }
        if (UpdateModel.explained(u)) u.manual?.let { section(R.string.update_manual, listOf(it)) }
        val asked = UpdateModel.asks(u, said)
        yes.visibility = if (asked) View.VISIBLE else View.GONE
        no.visibility = if (asked) View.VISIBLE else View.GONE
    }

    /** Once a second: a running update of an Orin that fell silent, or is heard again, changes the page by time alone. */
    private fun showHeard() {
        val u = update ?: return
        val live = LiveStore.screen(null)
        val now = UpdateModel.notice(u, live.orin)
        if (now != notice) show() else if (now == Notice.UNKNOWN) title.text = updateUnknown(this, live)
    }

    private fun titleOf(u: OrinUpdate, said: Answer): Int = when (u.state) {
        "offered" -> when {
            UpdateModel.asks(u, said) -> R.string.update_asked
            said == Answer.NO -> R.string.update_said_no
            else -> R.string.update_soon
        }
        "waiting" -> R.string.update_waiting
        "running" -> R.string.update_running
        "applied" -> R.string.update_applied
        "rolled-back" -> R.string.update_rolled_back
        "failed" -> R.string.update_failed
        else -> if (u.step == STEP_USER) R.string.update_said_no else R.string.update_refused
    }

    private fun section(label: Int, lines: List<String>) {
        body.addView(line(getString(label), R.color.label, TOP))
        for (l in lines) body.addView(line(l, R.color.text, 0))
    }

    private fun line(text: String, color: Int, top: Int): TextView {
        val t = TextView(this)
        t.text = text
        t.setTextColor(getColor(color))
        t.textSize = TEXT_SP
        t.setPadding(0, top, 0, 0)
        return t
    }

    private companion object {
        const val TEXT_SP = 24f
        const val TOP = 12
        const val TICK_MS = 1000L

        /** ota-lite's step for a no of the user's. */
        const val STEP_USER = "consent"

        val KINDS: Map<String, Int> = mapOf(
            "recall" to R.string.kind_recall,
            "safety" to R.string.kind_safety,
            "security" to R.string.kind_security,
            "function" to R.string.kind_function,
        )
    }
}
