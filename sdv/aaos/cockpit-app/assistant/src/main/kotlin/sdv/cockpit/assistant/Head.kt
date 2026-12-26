package sdv.cockpit.assistant

import java.util.Base64
import kotlin.math.exp

/**
 * The linear head: one row of weights per label over the model's vector, then a softmax. sdv/aaos/assistant/head.py
 * writes its file, head.txt: a line `threshold T`, then per label `LABEL SCALE BIAS BASE64`, the weights as signed bytes
 * that SCALE multiplies. NONE is a label like the others; it stands for no command.
 */
class Head private constructor(private val threshold: Double, private val rows: List<Row>) {

    private class Row(val command: Command?, val scale: Double, val bias: Double, val weights: ByteArray)

    val dimension: Int get() = rows[0].weights.size

    /** The command whose probability is the highest and at least the threshold; null for NONE, for a lower one, and
     *  for a vector of another size or with a value that is not finite. */
    fun command(vector: FloatArray): Command? {
        if (vector.size != dimension || vector.any { !it.isFinite() }) return null
        val scores = rows.map { r ->
            var sum = 0.0
            for (i in vector.indices) sum += r.weights[i] * vector[i].toDouble()
            sum * r.scale + r.bias
        }
        val max = scores.max()
        val total = scores.sumOf { exp(it - max) }
        return if (1.0 / total >= threshold) rows[scores.indexOf(max)].command else null
    }

    companion object {
        const val NONE = "NONE"

        /** The head built with the app. */
        fun load(): Head = Head::class.java.getResourceAsStream("head.txt")!!
            .use { parse(it.readBytes().toString(Charsets.US_ASCII)) }

        /** The head in [text]; throws unless it holds every command and NONE once each, with rows of one size. */
        fun parse(text: String): Head {
            val lines = text.trimEnd('\n').split("\n")
            val threshold = lines[0].removePrefix("threshold ").toDouble()
            require(threshold > 0.5 && threshold < 1.0) { "threshold" }
            val names = ArrayList<String>()
            val rows = lines.drop(1).map { line ->
                val (label, scale, bias, weights) = line.split(" ")
                names += label
                val command = if (label == NONE) null else Command.valueOf(label)
                Row(command, scale.toDouble(), bias.toDouble(), Base64.getDecoder().decode(weights))
            }
            require(names.sorted() == (Command.entries.map { it.name } + NONE).sorted()) { "labels" }
            require(rows.all { it.weights.size == rows[0].weights.size && it.weights.isNotEmpty() }) { "row sizes" }
            return Head(threshold, rows)
        }
    }
}
