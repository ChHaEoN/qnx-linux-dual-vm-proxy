package sdv.cockpit.assistant

import java.io.File

/** The phrase lists of sdv/aaos/assistant/. */
object Phrases {
    /** [label] is a command's name, `COMMAND=N` for a set point with its number, or NONE. */
    data class Phrase(val label: String, val language: String, val kind: String, val text: String)

    private fun lines(name: String): List<List<String>> =
        File(System.getProperty("assistant.phrases"), name).readText(Charsets.UTF_8).split("\n")
            .filter { it.isNotEmpty() && !it.startsWith("#") }.map { it.split("\t") }

    fun heldOut(name: String): List<Phrase> =
        lines(name).map { (label, lang, kind, text) -> Phrase(label, lang, kind, text) }

    fun training(): List<Phrase> = lines("train.tsv").map { (label, lang, text) -> Phrase(label, lang, "train", text) }

    /** An answer in the list's label form. */
    fun name(a: Answer): String = when (a) {
        is Answer.NotUnderstood -> Head.NONE
        is Answer.Proposal -> a.command.name + (a.celsius?.let { "=" + it.toString().removeSuffix(".0") } ?: "")
    }
}
