package sdv.cockpit

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Whether the board's restore pass has ended, from the setting its script writes (sdv/aaos/device/car_units_persist.sh). */
class RestoreModelTest {

    @Test
    fun onlyTheMarkOfThisBootEndsThePass() {
        assertTrue(RestoreModel.ended("42", 42))
        for (said in listOf(null, "", "0", "1", "41", "43", "042", "+42", " 42", "42 ", "null")) {
            assertFalse("$said", RestoreModel.ended(said, 42))
        }
    }

    @Test
    fun withoutABootCountThePassHasNotEnded() {
        for (boot in listOf(null, 0, -1)) for (said in listOf(null, "0", "-1", "null")) {
            assertFalse("$said $boot", RestoreModel.ended(said, boot))
        }
    }

    @Test
    fun theSettingIsTheScripts() {
        assertEquals("sdv_units_restored", RestoreModel.SETTING)
    }
}
