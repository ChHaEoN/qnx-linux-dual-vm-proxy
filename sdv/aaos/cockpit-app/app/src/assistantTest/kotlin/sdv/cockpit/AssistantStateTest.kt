package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class AssistantStateTest {
    private val a = Pending("0x11400602", Reading.Int32(0x72))
    private val b = Pending("0x15600503:0x1", Reading.Float32(21.0f))

    private fun loaded() = AssistantState().also { it.loaded(true) }

    private fun AssistantState.ask(p: Pending) = assertTrue(answered(asked(), Offer.Confirm(p)))

    private fun line(text: Note.Fixed) = Note.Line(text)

    @Test
    fun theEndOfAnOlderWriteLeavesTheQuestionAloneAndNamesItself() {
        val s = loaded()
        s.ask(a)
        assertSame(a, s.confirm(a))
        s.judged(a, null)
        s.ask(b)
        assertSame(b, s.shown)
        assertFalse("one write at a time", s.canConfirm)
        assertNull(s.confirm(b))
        s.written(true)                                 // A is done
        assertSame("the question is still B", b, s.shown)
        assertEquals(Note.Write(a, true), s.note)
        assertTrue(s.canConfirm)
        assertNull("A is not confirmed again", s.confirm(a))
        assertSame(b, s.confirm(b))
        s.judged(b, null)
        s.written(false)
        assertEquals(Note.Write(b, false), s.note)
        assertNull(s.shown)
    }

    @Test
    fun onlyTheVeryProposalShownIsConfirmedAndOnce() {
        val s = loaded()
        assertNull(s.confirm(a))
        s.ask(a)
        assertNull(s.confirm(a.copy()))
        assertSame(a, s.confirm(a))
        assertNull(s.confirm(a))
        s.judged(a, Refusal.OFF_GRID)
        assertEquals(Note.Refused(Refusal.OFF_GRID), s.note)
        s.ask(b)
        assertTrue("a refused write does not hold the next", s.canConfirm)
    }

    @Test
    fun aDropTakesTheProposalAndTheOpenQuestionButNotTheRunningWrite() {
        val s = loaded()
        s.ask(a)
        s.drop()
        assertNull(s.shown)
        assertEquals(line(Note.Fixed.DROPPED), s.note)
        assertNull(s.confirm(a))
        val open = s.asked()
        s.drop()
        assertFalse("its answer comes too late", s.answered(open, Offer.Confirm(a)))
        assertNull(s.shown)
        s.ask(a)
        s.judged(s.confirm(a)!!, null)
        s.drop()
        assertEquals("nothing was there to drop", Note.Write(a, null), s.note)
        s.written(true)
        assertEquals(Note.Write(a, true), s.note)
    }

    @Test
    fun anAnswerToAnOlderQuestionIsDropped() {
        val s = loaded()
        val first = s.asked()
        val second = s.asked()
        assertFalse(s.answered(first, Offer.Confirm(a)))
        assertEquals(line(Note.Fixed.READING), s.note)
        assertTrue(s.answered(second, null))
        assertEquals(line(Note.Fixed.NOT_UNDERSTOOD), s.note)
        assertFalse(s.answered(second, Offer.Confirm(a)))
        assertNull(s.shown)
    }

    @Test
    fun typingBeforeTheModelIsLoadedChangesNothing() {
        val s = AssistantState()
        s.drop()
        assertEquals(line(Note.Fixed.LOADING), s.note)
        s.loaded(false)
        s.drop()
        assertEquals(line(Note.Fixed.UNAVAILABLE), s.note)
    }
}
