package sdv.cockpit.assistant

import com.google.ai.edge.litertlm.Backend
import com.google.ai.edge.litertlm.EmbeddingEngine
import com.google.ai.edge.litertlm.EmbeddingEngineConfig
import com.google.ai.edge.litertlm.InputData
import java.io.File
import java.security.MessageDigest

/** The one model file the assistant loads: IBM's granite-embedding-311m-multilingual-r2 (Apache-2.0) as LiteRT's own
 *  organisation converted it. The head is trained for this file only. It is in neither the repo nor the APK. */
object ModelFile {
    const val NAME = "granite-embedding-311m-r2_wi8fc.litertlm"
    const val SHA256 = "1f725b8d24cd61c7072b7185ec2d4e5d5c874813de3acc374954002ad4da47dc"
    const val BYTES = 332_398_592L

    /** Whether [file] is that model, by its size and then its SHA-256. */
    fun isPinned(file: File): Boolean = file.isFile && file.length() == BYTES && sha256(file) == SHA256

    internal fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(1 shl 20)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }
}

/** The model on the device's CPU, through LiteRT-LM: a text in, its vector out. The file holds the tokenizer. Blocking:
 *  never called on the main thread. */
class Embedder(model: File, threads: Int) : AutoCloseable {
    private val engine = EmbeddingEngine(
        EmbeddingEngineConfig(modelPath = model.path, backend = Backend.CPU(threads)),
    )

    init {
        try {
            engine.initialize()
        } catch (e: Throwable) {
            engine.close()
            throw e
        }
    }

    fun embed(text: String): FloatArray = engine.computeEmbedding(listOf(InputData.Text(text))).embedding

    override fun close() = engine.close()
}
