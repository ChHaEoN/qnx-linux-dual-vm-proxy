package sdv.cockpit

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences

/**
 * The Orin's update, as sdv-cockpit-push sends it: one explicit broadcast with [UpdateChannel.ACTION]. Not exported, as
 * [StatusReceiver] is not. An accepted update replaces the stored one; the result's data is the user's answer to it, so
 * the Orin asks and this app never calls. The result code is [StatusChannel.TAKEN] only once the update is written.
 */
class UpdateReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        resultCode = StatusChannel.REFUSED
        if (intent.action != UpdateChannel.ACTION) return
        val (extra, nonce) = try {
            intent.getStringExtra(UpdateChannel.UPDATE) to intent.getStringExtra(UpdateChannel.NONCE)
        } catch (e: RuntimeException) {
            return      // extras that cannot be read: nothing taken
        }
        val lines = UpdateModel.decode(extra) ?: return
        if (UpdateModel.isNone(lines)) {
            if (UpdateStore.clear(context)) resultCode = StatusChannel.TAKEN
            return
        }
        val update = UpdateModel.accept(lines) ?: return
        if (!UpdateStore.save(context, lines)) return
        resultData = UpdateModel.reply(update, nonce, UpdateStore.answer(context, update))
        resultCode = StatusChannel.TAKEN
    }
}

/** The line for an update of which the Orin says nothing more. */
fun updateUnknown(context: Context, live: LiveScreen): String =
    if (live.orin == Heard.SILENT) context.getString(R.string.update_unknown, live.silentS)
    else context.getString(R.string.update_unknown_never)

/** Where the last accepted update and the user's answer are kept: the app's own preferences, so how an update ended can be
 *  read after a restart. An answer is kept with the offer it was given to and counts for no other. */
object UpdateStore {
    private const val PREFS = "orin_update"
    private const val LINES = "lines"
    private const val OFFER = "offer"
    private const val ANSWER = "answer"

    fun prefs(context: Context): SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun save(context: Context, lines: String): Boolean {
        val p = prefs(context)
        val keep = UpdateModel.toKeep(lines)
        return p.getString(LINES, null) == keep || p.edit().putString(LINES, keep).commit()
    }

    fun clear(context: Context): Boolean = prefs(context).edit().clear().commit()

    fun load(context: Context): OrinUpdate? = UpdateModel.kept(prefs(context).getString(LINES, null))

    fun answer(context: Context, update: OrinUpdate): Answer {
        val p = prefs(context)
        return UpdateModel.answerTo(update, p.getString(OFFER, null), p.getString(ANSWER, null))
    }

    fun keep(context: Context, update: OrinUpdate, answer: Answer): Boolean =
        prefs(context).edit().putString(OFFER, update.offer).putString(ANSWER, answer.word).commit()
}
