package sdv.cockpit

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.zip.CRC32

// The cockpit's record of its own faults, in the form of every board (sdv/cpp/faultlog/README.md; tests/test_sdv_faultlog.py reads what
// this writes with the Linux boards' program). No Android import: the JVM tests on the PC hold all of it. FaultKeeper feeds it.

/** When a fault was seen: the wall clock (0 when it was not set), the time since the board started, and a word for that start. */
data class FaultTime(val wallMs: Long, val upMs: Long, val boot: String)

class FaultRecord(private val directory: File) {

    /** Writes one fault, or counts it when the same one was written less than [HOLD_MS] ago in this start of the board. A record that
     *  cannot be written is lost and the app goes on: false. */
    @Synchronized
    fun add(part: String, code: String, at: FaultTime): Boolean {
        if (!WORD.matches(part) || part.length > WORD_MAX || !WORD.matches(code) || code.length > WORD_MAX || !BOOT.matches(at.boot)) return false
        val key = "$part $code"
        val last = held[key]
        if (last != null && at.upMs - last.upMs in 0 until HOLD_MS) {
            last.more++
            return true
        }
        return try {
            write(part, code, 1 + (last?.more ?: 0), at)
            held[key] = Held(at.upMs)
            true
        } catch (e: IOException) {
            false
        }
    }

    private class Held(val upMs: Long, var more: Long = 0)

    private val held = HashMap<String, Held>()

    private fun write(part: String, code: String, times: Long, at: FaultTime) {
        if (!directory.isDirectory && !directory.mkdirs()) throw IOException("no directory")
        val file = File(directory, FILE)
        val older = File(directory, OLDER)
        val wall = if (at.wallMs >= CLOCK_SET_MS) at.wallMs else 0L
        val body = "{\"v\":1,\"seq\":${lastSeq(file, older) + 1},\"t\":$wall,\"up\":${at.upMs},\"boot\":\"${at.boot}\",\"board\":\"$BOARD\"," +
            "\"part\":\"$part\",\"code\":\"$code\",\"kind\":\"fault\",\"n\":$times"
        val line = body + ",\"crc\":\"" + crc(body) + "\"}\n"
        if (file.length() + line.length + 1 > FILE_MAX) Files.move(file.toPath(), older.toPath(), StandardCopyOption.REPLACE_EXISTING)
        val torn = file.length() > 0 && RandomAccessFile(file, "r").use {
            it.seek(it.length() - 1)
            it.read() != '\n'.code
        }
        FileOutputStream(file, true).use {
            it.write(((if (torn) "\n" else "") + line).toByteArray(Charsets.US_ASCII))
            it.fd.sync()
        }
    }

    private fun lastSeq(vararg files: File): Long {
        for (f in files) {
            if (!f.isFile) continue
            for (l in f.readLines(Charsets.ISO_8859_1).asReversed()) if (whole(l)) return SEQ.find(l)!!.groupValues[1].toLong()
        }
        return 0
    }

    companion object {
        const val BOARD = "pi5"
        const val FILE = "faults.jsonl"
        const val OLDER = "faults.1.jsonl"
        const val FILE_MAX = 128 * 1024
        const val HOLD_MS = 600_000L
        const val CLOCK_SET_MS = 1_735_689_600_000L
        const val WORD_MAX = 48
        private val WORD = Regex("[a-z0-9]([a-z0-9-]*[a-z0-9])?")
        private val BOOT = Regex("[0-9a-f]{8}")
        private val SEQ = Regex("^\\{\"v\":1,\"seq\":([0-9]{1,15}),")

        fun crc(text: String): String {
            val c = CRC32()
            c.update(text.toByteArray(Charsets.ISO_8859_1))
            return "%08x".format(c.value)
        }

        /** Whether the line is one of the form, with nothing torn or altered. */
        fun whole(line: String): Boolean {
            val at = line.lastIndexOf(",\"crc\":\"")
            return at > 0 && SEQ.containsMatchIn(line) && line.substring(at) == ",\"crc\":\"" + crc(line.substring(0, at)) + "\"}"
        }
    }
}
