package sdv.cockpit

import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// JVM tests of the update page's pure model, PC only (hosted CI builds no Android). Every value is made up; nothing here
// is a result.
class UpdateModelTest {

    private val digest = "sha256:" + "ab".repeat(32)
    private val lines = listOf(
        "state=offered", "ask=7", "statement=$digest", "app=hard-brake-hazard", "version=2.1.0", "confirm=yes", "kind=safety",
        "purpose=Why = this", "change=One", "change=Two", "minutes=2", "unavailable=The lamp", "instruction=Park",
    )

    private fun text(l: List<String>) = l.joinToString("") { "$it\n" }
    private fun with(vararg replace: Pair<String, String?>): List<String> {
        val r = replace.toMap()
        return lines.mapNotNull { l -> val k = l.substringBefore("="); if (k in r) r[k]?.let { "$k=$it" } else l }
    }
    private fun update(vararg replace: Pair<String, String?>) = UpdateModel.accept(text(with(*replace)))!!

    @Test fun takesEachField() {
        assertEquals(
            OrinUpdate(
                "offered", null, 7, digest, "hard-brake-hazard", "2.1.0", true, "safety", "Why = this", listOf("One", "Two"), 2,
                listOf("The lamp"), listOf("Park"), null, null,
            ),
            UpdateModel.accept(text(lines)),
        )
        val more = UpdateModel.accept(text(with("state" to "refused", "unavailable" to null, "confirm" to "no") + "step=consent" + "manual=Chapter A"))!!
        assertEquals(listOf("refused", "consent", "Chapter A", false, emptyList<String>()),
            listOf(more.state, more.step, more.manual, more.confirm, more.unavailable))
    }

    @Test fun refusesARecordOffItsRulesWhole() {
        val bad = listOf(
            with("state" to "none"), with("state" to null), with("ask" to "-1"), with("ask" to "07"), with("ask" to "9".repeat(19)),
            with("statement" to "sha256:ab"), with("confirm" to "1"), with("kind" to "other"), with("purpose" to ""),
            with("purpose" to "x".repeat(201)), with("purpose" to "a\tb"), with("purpose" to "\u00fc"), with("change" to null),
            with("minutes" to "0"), with("minutes" to "601"), with("instruction" to null), with("app" to null),
            with("version" to null), lines + "state=offered", lines + "other=x", lines + "nokey", lines + "",
            lines + List(3) { "change=x" },
        )
        for (l in bad) assertNull("$l", UpdateModel.accept(text(l)))
        assertNull(UpdateModel.accept(text(lines).dropLast(1)))
        assertNull(UpdateModel.accept(null))
        assertNull(UpdateModel.accept(""))
    }

    @Test fun theExtraIsBase64urlOfAscii() {
        val e = Base64.getUrlEncoder().withoutPadding()
        assertEquals(text(lines), UpdateModel.decode(e.encodeToString(text(lines).toByteArray())))
        assertTrue(UpdateModel.isNone(UpdateModel.decode(e.encodeToString("state=none\n".toByteArray()))!!))
        assertFalse(UpdateModel.isNone(text(lines)))
        for (x in listOf(null, "a b", "a+/b", "a".repeat(UpdateChannel.MAX_CHARS + 1), e.encodeToString("\u00fc".toByteArray()))) {
            assertNull("$x", UpdateModel.decode(x))
        }
    }

    @Test fun anAnswerCountsForItsOfferOnly() {
        val u = update()
        assertEquals("7 $digest", u.offer)
        val nonce = "0f".repeat(16)
        assertEquals("7 $digest $nonce yes", UpdateModel.reply(u, nonce, Answer.YES))
        assertEquals("7 $digest $nonce none", UpdateModel.reply(u, nonce, Answer.NONE))
        assertEquals("7 $digest yes", UpdateModel.reply(u, null, Answer.YES))
        for (x in listOf("", nonce + "0", nonce.uppercase(), "$nonce yes")) assertNull(x, UpdateModel.reply(u, x, Answer.YES))
        assertEquals(Answer.YES, UpdateModel.answerTo(u, u.offer, "yes"))
        assertEquals(Answer.NONE, UpdateModel.answerTo(update("ask" to "8"), u.offer, "yes"))
        assertEquals(Answer.NONE, UpdateModel.answerTo(update("statement" to "sha256:" + "cd".repeat(32)), u.offer, "yes"))
        assertEquals(Answer.NONE, UpdateModel.answerTo(u, u.offer, "maybe"))
        assertEquals(Answer.NONE, UpdateModel.answerTo(u, null, null))
    }

    @Test fun theButtonsAskOnlyWhileAnOfferWantsAYes() {
        val u = update()
        assertEquals(listOf(true, true, false, false), Answer.entries.map { UpdateModel.asks(u, it) })
        assertEquals(listOf(true, true, false, false), Answer.entries.map { UpdateModel.open(u, it) })
        val told = update("confirm" to "no")
        assertTrue(Answer.entries.none { UpdateModel.asks(told, it) })
        assertEquals(listOf(true, false, false, false), Answer.entries.map { UpdateModel.open(told, it) })
        for (s in UpdateChannel.STATES.drop(1)) {
            assertTrue(s, Answer.entries.none { UpdateModel.asks(update("state" to s), it) || UpdateModel.open(update("state" to s), it) })
        }
    }

    @Test fun theInstructionsHoldOnlyUntilTheUpdateHasEndedOrIsDeclined() {
        for (s in UpdateChannel.STATES) {
            val before = s in listOf("offered", "waiting", "running")
            assertEquals(s, listOf(before, before, before, false), Answer.entries.map { UpdateModel.ahead(update("state" to s), it, Heard.RECEIVING) })
            assertEquals(s, s != "failed", UpdateModel.explained(update("state" to s)))
        }
    }

    @Test fun anotherOfferOrStateStartsAtItsTopAndTheSameTextStaysWhereItIs() {
        assertTrue(UpdateModel.turned(null, update()) && UpdateModel.turned(update(), null))
        assertTrue(UpdateModel.turned(update(), update("ask" to "8")) && UpdateModel.turned(update(), update("state" to "failed")))
        assertTrue(!UpdateModel.turned(update(), update()) && !UpdateModel.turned(null, null))
    }

    @Test fun aYesNeedsTheEndOfThisOffersTextAndTheCarsWord() {
        assertEquals(listOf(false, false, true, true, true, false, false),
            listOf(0 to 400, 599 to 400, 600 to 400, 700 to 400, 0 to 1000, 0 to 0, 1000 to 0).map { (top, height) ->
                UpdateModel.endInSight(top, height, 1000) })
        assertTrue(!UpdateModel.endInSight(0, 400, 0))
        val u = update()
        assertTrue(UpdateModel.mayInstall(u, u.offer, false))
        for ((read, required) in listOf(null to false, update("ask" to "8").offer to false, u.offer to true, u.offer to null)) {
            assertTrue("$read $required", !UpdateModel.mayInstall(u, read, required))
        }
        assertTrue(!UpdateModel.mayInstall(null, u.offer, false))
    }

    @Test fun theMainScreenTellsOfAnUpdateThatRunsOrFailedAndOfNoOther() {
        assertEquals(mapOf("running" to Notice.RUNNING, "failed" to Notice.FAILED),
            UpdateChannel.STATES.associateWith { UpdateModel.notice(update("state" to it), Heard.RECEIVING) }.filterValues { it != null })
        assertEquals("a".repeat(40), UpdateModel.shortName(update("app" to "a".repeat(40))))
        assertEquals("a".repeat(37) + "...", UpdateModel.shortName(update("app" to "a".repeat(41))))
        val named = UpdateModel.accept(text(lines + "function=Hazard lights on hard braking"))!!
        assertEquals("Hazard lights on hard braking", UpdateModel.shortName(named))
    }

    @Test fun aRunningUpdateOfASilentOrinIsUnknownAndAFailedOneStaysFailed() {
        for (heard in listOf(Heard.SILENT, Heard.NEVER)) {
            assertEquals(mapOf("running" to Notice.UNKNOWN, "failed" to Notice.FAILED),
                UpdateChannel.STATES.associateWith { UpdateModel.notice(update("state" to it), heard) }.filterValues { it != null })
            assertTrue(!UpdateModel.ahead(update("state" to "running"), Answer.YES, heard))
            assertTrue(UpdateModel.ahead(update("state" to "waiting"), Answer.YES, heard))
        }
    }

    @Test fun theKeptUpdateIsReadBackAsItWasAlsoWithTheBlanksOfAnAndroidFile() {
        val stored = UpdateModel.toKeep(text(lines))
        assertTrue(!stored.last().isWhitespace())
        for (s in listOf(stored, stored + "\n    ")) assertEquals(update(), UpdateModel.kept(s))
        assertEquals(null, UpdateModel.kept(null))
    }

    @Test fun beingShownTakesBackNoAnswer() {
        assertEquals(listOf(Answer.SHOWN, Answer.SHOWN, Answer.YES, Answer.NO), Answer.entries.map { UpdateModel.afterShown(update(), it) })
        assertEquals(Answer.NONE, UpdateModel.afterShown(update("state" to "running"), Answer.NONE))
    }
}
