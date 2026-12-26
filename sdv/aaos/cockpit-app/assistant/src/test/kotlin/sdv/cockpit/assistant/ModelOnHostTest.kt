package sdv.cockpit.assistant

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/** The real model on the PC, with the head as built, on the lists it was not trained on. Skipped without -PassistantModel. */
class ModelOnHostTest {

    private fun embedder(): Embedder {
        val path = System.getProperty("assistantModel")
        assumeTrue("no -PassistantModel", path != null)
        val file = File(path!!)
        assertTrue(ModelFile.isPinned(file))
        return Embedder(file, 4)
    }

    @Test
    fun heldOutPhrases() {
        embedder().use { e ->
            val interpreter = Interpreter(Head.load(), e::embed)
            val wrong = ArrayList<String>()
            val missed = ArrayList<String>()
            for (p in Phrases.heldOut("heldout.tsv") + Phrases.heldOut("heldout2.tsv") + Phrases.heldOut("reviewed.tsv")) {
                val got = Phrases.name(interpreter.read(p.text))
                when {
                    got == p.label -> Unit
                    got == Head.NONE -> missed += "${p.label}: ${p.text}"
                    else -> wrong += "${p.label} read as $got: ${p.text}"
                }
            }
            println("held out: not understood ${missed.size}, wrong ${wrong.size}")
            (missed.map { "MISSED $it" } + wrong.map { "WRONG $it" }).forEach(::println)
            assertEquals("a wrong proposal", emptyList<String>(), wrong)
        }
    }

    /** Reads the file -PassistantSentences names, one sentence per line, and writes beside it FILE.out: per line what the
     *  assistant would propose, a tab and the sentence. It judges nothing. */
    @Test
    fun proposalsForAFileOfSentences() {
        val path = System.getProperty("assistantSentences")
        assumeTrue("no -PassistantSentences", path != null)
        embedder().use { e ->
            val interpreter = Interpreter(Head.load(), e::embed)
            val lines = File(path!!).readText(Charsets.UTF_8).removePrefix("\uFEFF").split("\n").map { it.trimEnd('\r') }
            File("$path.out").writeText(
                lines.filter { it.isNotBlank() }.joinToString("") { "${Phrases.name(interpreter.read(it))}\t$it\n" },
            )
        }
    }

    /** For head.py: one line per training phrase, its vector as Base64 of little-endian floats. */
    @Test
    fun dumpTrainingVectors() {
        val out = System.getProperty("assistantDump")
        assumeTrue("no -PassistantDump", out != null)
        embedder().use { e ->
            File(out!!).printWriter().use { w ->
                for (p in Phrases.training()) {
                    val v = e.embed(p.text)
                    val b = java.nio.ByteBuffer.allocate(4 * v.size).order(java.nio.ByteOrder.LITTLE_ENDIAN)
                    v.forEach { b.putFloat(it) }
                    w.print(java.util.Base64.getEncoder().encodeToString(b.array()) + "\n")
                }
            }
        }
    }
}
