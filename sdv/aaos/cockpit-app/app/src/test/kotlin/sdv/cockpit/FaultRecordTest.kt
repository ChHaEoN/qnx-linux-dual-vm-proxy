package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

// JVM tests of the cockpit's fault record, PC only. Every value is made up.
class FaultRecordTest {
    @get:Rule val folder = TemporaryFolder()

    private val t = FaultTime(1_800_000_000_000, 5_000, "0000002a")
    private fun file() = File(folder.root, "faults/faults.jsonl")
    private fun record() = FaultRecord(File(folder.root, "faults"))

    @Test fun writesTheFormOfEveryBoard() {
        assertTrue(record().add("cockpit-app", "ended", t))
        // tests/test_sdv_faultlog.py gives this same line to the Linux boards' program
        assertEquals(
            "{\"v\":1,\"seq\":1,\"t\":1800000000000,\"up\":5000,\"boot\":\"0000002a\",\"board\":\"pi5\",\"part\":\"cockpit-app\"," +
                "\"code\":\"ended\",\"kind\":\"fault\",\"n\":1,\"crc\":\"374300a8\"}\n", file().readText())
    }

    @Test fun outlivesTheProcessAndATornLine() {
        record().add("cockpit-app", "ended", t)
        file().appendText("{\"v\":1,\"seq\":2,\"t\":18")
        assertTrue(record().add("orin-link", "silent", t.copy(boot = "0000002b")))
        val lines = file().readLines()
        assertEquals(listOf(true, false, true), lines.map(FaultRecord::whole))
        assertTrue(lines[2].startsWith("{\"v\":1,\"seq\":2,"))
    }

    @Test fun countsTheSameFaultWithinTenMinutes() {
        val r = record()
        for (i in 0L until 50L) assertTrue(r.add("orin-link", "silent", t.copy(upMs = 5_000 + i)))
        assertEquals(1, file().readLines().size)
        r.add("orin-link", "silent", t.copy(upMs = 5_000 + FaultRecord.HOLD_MS))
        assertTrue(file().readLines().last().contains("\"n\":50,"))
    }

    @Test fun staysBounded() {
        val r = record()
        for (i in 0L until 3000L) r.add("orin-link", "silent", t.copy(upMs = i * FaultRecord.HOLD_MS))
        val files = File(folder.root, "faults").listFiles()!!.sortedBy { it.name }
        assertEquals(listOf("faults.1.jsonl", "faults.jsonl"), files.map { it.name })
        assertTrue(files.all { it.length() <= FaultRecord.FILE_MAX })
        assertTrue(file().readLines().last().startsWith("{\"v\":1,\"seq\":3000,"))
    }

    @Test fun aClockThatWasNeverSetIsNoTimeAndAnAddressIsNoWord() {
        record().add("cockpit-app", "ended", t.copy(wallMs = 60_000))
        assertTrue(file().readText().contains("\"t\":0,"))
        for (w in listOf("203.0.113.7", "Name", "", "-a", "a".repeat(49))) assertFalse(record().add(w, "ended", t))
        assertEquals(1, file().readLines().size)
    }
}
