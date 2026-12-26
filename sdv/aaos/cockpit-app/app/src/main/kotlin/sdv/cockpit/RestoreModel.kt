package sdv.cockpit

/**
 * Whether the board has ended its pass over the saved settings (sdv/aaos/device/car_units_persist.sh). The script's own
 * marker is a vendor property, which an ordinary app may not read, so it says the same in one of Android's global settings:
 * the count of the boot whose pass has ended, 0 while one runs. Anything else, a count of another boot, no setting (a script
 * that does not write it) and a boot with no count included, is a pass that has not ended.
 */
object RestoreModel {

    const val SETTING = "sdv_units_restored"

    fun ended(said: String?, boot: Int?): Boolean = boot != null && boot > 0 && said == boot.toString()
}
