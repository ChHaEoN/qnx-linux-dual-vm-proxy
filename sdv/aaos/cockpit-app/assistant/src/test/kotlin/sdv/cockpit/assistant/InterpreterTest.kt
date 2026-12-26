package sdv.cockpit.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** The rules around the model, with a made head whose vector picks the label: no model file is needed. */
class InterpreterTest {
    private val labels = Command.entries.map { it.name } + Head.NONE

    /** A head whose row i has 100 at place i: a one-hot vector times [strength] picks label i. */
    private fun headText(threshold: String = "0.60"): String {
        val rows = labels.mapIndexed { i, name ->
            val w = ByteArray(labels.size)
            w[i] = 100
            "$name 0.1 0 " + java.util.Base64.getEncoder().encodeToString(w)
        }
        return (listOf("threshold $threshold") + rows).joinToString("\n") + "\n"
    }

    private fun vector(label: String, strength: Float = 1f) =
        FloatArray(labels.size).also { it[labels.indexOf(label)] = strength }

    private fun read(label: String, text: String, strength: Float = 1f): Answer =
        Interpreter(Head.parse(headText())) { vector(label, strength) }.read(text)

    @Test
    fun aLabelBecomesItsCommandAndNoneOrALowScoreDoesNot() {
        assertEquals(Answer.Proposal(Command.TIRE_BAR, null), read("TIRE_BAR", "tyres in bar"))
        assertEquals(Answer.Proposal(Command.LEFT_UP, null), read("LEFT_UP", "left warmer"))
        assertSame(Answer.NotUnderstood, read(Head.NONE, "tyres in bar"))
        assertSame(Answer.NotUnderstood, read("TIRE_BAR", "tyres in bar", 0.1f))
    }

    @Test
    fun aVectorOfAnotherSizeOrNotFiniteIsNotUnderstood() {
        val head = Head.parse(headText())
        assertNull(head.command(FloatArray(3)))
        assertNull(head.command(vector("TIRE_BAR").also { it[0] = Float.NaN }))
    }

    @Test
    fun theModelIsNotAskedForAnEmptyOrLongText() {
        val i = Interpreter(Head.parse(headText())) { throw AssertionError("asked") }
        for (t in listOf("", "   ", "\n", "a".repeat(Interpreter.MAX_CHARS + 1))) assertSame(Answer.NotUnderstood, i.read(t))
    }

    @Test
    fun aSetPointNeedsExactlyOneNumber() {
        for ((text, c) in mapOf("left 21 degrees" to 21f, "links 21,5 Grad" to 21.5f, "21.5 degrees on the left" to 21.5f,
                "left temperature to 20 please" to 20f, "links 20\u00B0" to 20f, "Links auf 20 \u00B0C." to 20f)) {
            assertEquals(text, Answer.Proposal(Command.LEFT_SET, c), read("LEFT_SET", text))
        }
        for (text in listOf("left", "left twenty", "left 20 right 22", "left 20 to 22", "left 21.55 degrees", "left 121 degrees", "left -20 degrees",
                "links minus 20 Grad", "left 70 Fahrenheit", "left 70\u00B0F", "left 70 F", "left 2 1", "left x21", "1,000")) {
            assertSame(text, Answer.NotUnderstood, read("LEFT_SET", text))
        }
    }

    @Test
    fun anyOtherCommandWithANumberIsNotUnderstoodButPerHundred() {
        for ((c, t) in mapOf("LEFT_UP" to "left warmer", "DISTANCE_KM" to "km", "TIRE_BAR" to "bar",
                "SPEED_UNIT" to "speed in mph", "CONSUMPTION_DIST_VOL" to "km per litre")) {
            assertEquals(t, Answer.Proposal(Command.valueOf(c), null), read(c, t))
            assertSame(t, Answer.NotUnderstood, read(c, "$t 2"))
        }
        val per = "CONSUMPTION_VOL_DIST"
        assertEquals(Answer.Proposal(Command.CONSUMPTION_VOL_DIST, null), read(per, "litres per 100 km"))
        for (t in listOf("7 litres per 100 km", "1000 km", "100 of 100")) assertSame(t, Answer.NotUnderstood, read(per, t))
    }

    @Test
    fun everyWordMustBeOneTheCommandKnows() {
        val yes = listOf(
            Command.LEFT_UP to "make it a bit warmer on the left", Command.LEFT_UP to "Temperatur links erh\u00F6hen",
            Command.RIGHT_UP to "rechts W\u00C4RMER", Command.RIGHT_DOWN to "right side colder",
            Command.LEFT_SET to "I\u2019d like 22 degrees on the left", Command.RIGHT_SET to "Rechts bitte 23 Grad",
            Command.TEMP_UNIT_C to "in \u00B0C bitte", Command.DISTANCE_MI to "switch to miles",
            Command.EV_KWH to "battery in kilowatt-hours", Command.CONSUMPTION_VOL_DIST to "Liter pro 100 km",
            Command.CONSUMPTION_VOL_DIST to "consumption in l/100 km", Command.SPEED_UNIT to "Tacho in Meilen pro Stunde",
        )
        for ((c, t) in yes) assertTrue("$c: $t", Evidence.supports(c, t))
        // One word or sign more, none of them named in the check, and nothing stands.
        for ((c, t) in yes) for (more in listOf("not", "nicht", "zebra", "least", "h\u00F6chstens", "window", "\u0436", "%", "?", "-", "~", "<")) {
            for (s in listOf("$t $more", "$more $t")) assertTrue("$c: $s", !Evidence.supports(c, s))
        }
    }

    @Test
    fun knownWordsInAnotherFormAreNotTheCommand() {
        val no = listOf(
            Command.LEFT_UP to "rechts w\u00E4rmer", Command.LEFT_UP to "left cooler", Command.LEFT_UP to "warmer",
            Command.LEFT_UP to "left and right warmer", Command.LEFT_UP to "left up", Command.LEFT_UP to "less warmer left",
            Command.LEFT_UP to "it is warmer on the left", Command.RIGHT_UP to "raise the temperature right now",
            Command.LEFT_DOWN to "left lower", Command.LEFT_SET to "to the left 20 degrees",
            Command.LEFT_SET to "turn left 20 degrees", Command.LEFT_SET to "left 20", Command.LEFT_SET to "left 20-22 degrees",
            Command.DISTANCE_MI to "change miles", Command.DISTANCE_MI to "Meilen umstellen",
            Command.DISTANCE_MI to "switch from miles", Command.TEMP_UNIT_C to "Celsius and miles",
            Command.TEMP_UNIT_C to "temperature", Command.EV_WH to "battery in kWh", Command.DISTANCE_KM to "speed in km/h",
            Command.CONSUMPTION_VOL_DIST to "km per litre", Command.CONSUMPTION_DIST_VOL to "consumption",
            Command.SPEED_UNIT to "raise the speed", Command.SPEED_UNIT to "go at 50 mph",
        )
        for ((c, t) in no) assertTrue("$c: $t", !Evidence.supports(c, t))
    }

    /** A sentence in a third language, and one whose sense a word turns: no answer of the model makes a command of it. A
     *  mixture of the two languages it knows is the command its words say, and no other. */
    @Test
    fun aThirdLanguageOrAWordThatTurnsTheSenseIsNotUnderstoodWhateverTheModelSays() {
        val refused = listOf(
            "un peu plus chaud \u00E0 gauche", "20 degr\u00E9s \u00E0 droite", "la temperatura izquierda a 21 grados",
            "pi\u00F9 caldo a sinistra", "links graag warmer", "rechts 21 graden", "ciep\u0142o po lewej", "sol taraf 21 derece",
            "\u5DE6\u8FB9\u8C03\u9AD8", "v\u00E4nster 21 grader", "gauche warmer", "left 21 degr\u00E9s",
            "left not warmer", "never warmer on the left", "links nicht w\u00E4rmer", "links kein bisschen w\u00E4rmer",
            "left warmer than right", "anything but miles", "keine Meilen", "links ohne 21 Grad", "left 21 degrees or not",
        )
        for (t in refused) for (c in Command.entries) assertSame("$c: $t", Answer.NotUnderstood, Interpreter.judge(c, t))
        for ((t, want) in mapOf("left warmer" to Command.LEFT_UP, "links warmer please" to Command.LEFT_UP,
                "tyres bitte in bar" to Command.TIRE_BAR)) {
            for (c in Command.entries) {
                assertEquals("$c: $t", if (c == want) Answer.Proposal(c, null) else Answer.NotUnderstood, Interpreter.judge(c, t))
            }
        }
    }

    /** Whatever the model answers: no phrase of any list, the training phrases among them, gets a wrong proposal. */
    @Test
    fun theRulesAloneLetNoWrongCommandThrough() {
        val wrong = ArrayList<String>()
        for (p in Phrases.heldOut("heldout.tsv") + Phrases.heldOut("heldout2.tsv") + Phrases.heldOut("reviewed.tsv") +
                Phrases.training()) {
            for (c in Command.entries) {
                val got = Phrases.name(Interpreter.judge(c, p.text))
                val fits = if (p.kind == "train") got.substringBefore("=") == p.label else got == p.label
                if (got != Head.NONE && !fits) wrong += "${p.label} may be read as $got: ${p.text}"
            }
        }
        assertEquals(emptyList<String>(), wrong)
    }

    @Test
    fun theHeadBuiltWithTheAppIsWholeAndADamagedOneIsRefused() {
        assertEquals(768, Head.load().dimension)
        val good = headText()
        for (bad in listOf(good.replace("threshold 0.60", "threshold 0.40"), good.replace("LEFT_UP ", "RIGHT_UP "),
                good.lines().dropLast(2).joinToString("\n"), good.replace("NONE 0.1 0 ", "NONE 0.1 0 AAAA"))) {
            assertThrows(IllegalArgumentException::class.java) { Head.parse(bad) }
        }
    }

    @Test
    fun theListsDoNotOverlapAndCoverEveryCommandInBothLanguages() {
        fun norm(t: String) = t.lowercase().replace(Regex("[^\\p{L}\\d.,/]+"), " ").trim()
        val held = Phrases.heldOut("heldout.tsv")
        val all = held + Phrases.heldOut("heldout2.tsv")
        val trained = Phrases.training()
        assertEquals(emptySet<String>(), all.map { norm(it.text) }.toSet() intersect trained.map { norm(it.text) }.toSet())
        for (list in listOf(held, trained)) for (lang in listOf("en", "de")) {
            assertEquals(labels.toSet(), list.filter { it.language == lang }.map { it.label.substringBefore("=") }.toSet())
        }
        assertTrue(held.map { it.kind }.toSet() == setOf("cmd", "near", "drive", "junk"))
    }

    @Test
    fun aFileThatIsNotThePinnedModelIsRefused() {
        val f = java.io.File.createTempFile("assistant", ".litertlm")
        try {
            f.writeText("abc")
            assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", ModelFile.sha256(f))
            assertTrue(!ModelFile.isPinned(f))
        } finally {
            f.delete()
        }
    }
}
