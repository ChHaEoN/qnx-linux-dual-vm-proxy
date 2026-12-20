package sdv.cockpit

import android.car.Car
import android.car.VehiclePropertyIds
import android.car.VehicleUnit
import android.car.hardware.CarPropertyConfig
import android.car.hardware.property.AreaIdConfig
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

// The app's copies against the SDK's android.car.jar. The SDK's fields are compile-time constants, inlined by the
// compiler, so no android.car class is loaded on the JVM: a name the SDK does not have fails the build instead.
// VehicleLightState is not in the SDK's jar, so R6's codes are held by the pytest against vhal_map.py only.
class SdkConstantsTest {

    @Test fun theRowsAreTheSdksPropertyIds() {
        assertEquals(VehiclePropertyIds.PERF_VEHICLE_SPEED, VhalRows.R1_PERF_VEHICLE_SPEED)
        assertEquals(VehiclePropertyIds.PERF_VEHICLE_SPEED_DISPLAY, VhalRows.R2_PERF_VEHICLE_SPEED_DISPLAY)
        assertEquals(VehiclePropertyIds.PERF_STEERING_ANGLE, VhalRows.R3_PERF_STEERING_ANGLE)
        assertEquals(VehiclePropertyIds.GEAR_SELECTION, VhalRows.R4_GEAR_SELECTION)
        assertEquals(VehiclePropertyIds.CURRENT_GEAR, VhalRows.R5_CURRENT_GEAR)
        assertEquals(VehiclePropertyIds.HAZARD_LIGHTS_STATE, VhalRows.R6_HAZARD_LIGHTS_STATE)
    }

    @Test fun theCockpitIdsAreTheSdksPropertyIds() {
        // Every propId is the id CarPropertyManager takes, the SDK's constant. The speed units' key stays the table's
        // 0x11400605, the HAL's id that `cmd car_service` takes; the SDK's jar gives that property 0x11400604.
        val sdk = mapOf(
            "0x1140050e" to VehiclePropertyIds.HVAC_TEMPERATURE_DISPLAY_UNITS,
            "0x11400600" to VehiclePropertyIds.DISTANCE_DISPLAY_UNITS,
            "0x11400601" to VehiclePropertyIds.FUEL_VOLUME_DISPLAY_UNITS,
            "0x11400602" to VehiclePropertyIds.TIRE_PRESSURE_DISPLAY_UNITS,
            "0x11400603" to VehiclePropertyIds.EV_BATTERY_DISPLAY_UNITS,
            "0x11200604" to VehiclePropertyIds.FUEL_CONSUMPTION_UNITS_DISTANCE_OVER_VOLUME,
            "0x11400605" to VehiclePropertyIds.VEHICLE_SPEED_DISPLAY_UNITS,
        )
        for ((key, id) in sdk) assertEquals(key, id, CockpitTable.entry(key).propId)
        for (e in CockpitTable.ENTRIES.filter { it.kind == Kind.TEMP }) {
            assertEquals(e.key, VehiclePropertyIds.HVAC_TEMPERATURE_SET, e.propId)
        }
        val speedUnits = CockpitTable.ENTRIES.single { it.propId == VehiclePropertyIds.VEHICLE_SPEED_DISPLAY_UNITS }
        assertEquals("0x11400605", speedUnits.key)
    }

    @Test fun theGearsAreTheSdks() {
        assertEquals(android.car.VehicleGear.GEAR_UNKNOWN, VehicleGear.GEAR_UNKNOWN)
        assertEquals(android.car.VehicleGear.GEAR_NEUTRAL, VehicleGear.GEAR_NEUTRAL)
        assertEquals(android.car.VehicleGear.GEAR_REVERSE, VehicleGear.GEAR_REVERSE)
        assertEquals(android.car.VehicleGear.GEAR_PARK, VehicleGear.GEAR_PARK)
        assertEquals(android.car.VehicleGear.GEAR_DRIVE, VehicleGear.GEAR_DRIVE)
        assertEquals(android.car.VehicleGear.GEAR_FIRST, VehicleGear.GEAR_1)
        assertEquals(android.car.VehicleGear.GEAR_SECOND, VehicleGear.GEAR_2)
        assertEquals(android.car.VehicleGear.GEAR_THIRD, VehicleGear.GEAR_3)
        assertEquals(android.car.VehicleGear.GEAR_FOURTH, VehicleGear.GEAR_4)
        assertEquals(android.car.VehicleGear.GEAR_FIFTH, VehicleGear.GEAR_5)
        assertEquals(android.car.VehicleGear.GEAR_SIXTH, VehicleGear.GEAR_6)
        assertEquals(android.car.VehicleGear.GEAR_SEVENTH, VehicleGear.GEAR_7)
        assertEquals(android.car.VehicleGear.GEAR_EIGHTH, VehicleGear.GEAR_8)
        assertEquals(android.car.VehicleGear.GEAR_NINTH, VehicleGear.GEAR_9)
    }

    @Test fun theUnitNamesFollowTheSdksUnitCodes() {
        val sdk = mapOf(
            VehicleUnit.METER_PER_SEC to "m/s", VehicleUnit.MILES_PER_HOUR to "mph",
            VehicleUnit.KILOMETERS_PER_HOUR to "km/h", VehicleUnit.CELSIUS to "\u00B0C",
            VehicleUnit.FAHRENHEIT to "\u00B0F",
            VehicleUnit.KILOMETER to "km", VehicleUnit.MILE to "mi", VehicleUnit.LITER to "L",
            VehicleUnit.US_GALLON to "US gal", VehicleUnit.KILOPASCAL to "kPa", VehicleUnit.PSI to "psi",
            VehicleUnit.BAR to "bar", VehicleUnit.WATT_HOUR to "Wh", VehicleUnit.AMPERE_HOURS to "Ah",
            VehicleUnit.KILOWATT_HOUR to "kWh",
        )
        assertEquals(sdk, CockpitModel.UNIT_NAMES)
    }

    @Test fun theConfigCallsTheReaderMakesForTheGridAreTheSdks() {
        // CarReader takes HVAC_TEMPERATURE_SET's configArray and each area's min and max through these
        // calls. The lambda is compiled, never called (no android.car class is loaded on the JVM): a call or a type
        // the SDK's jar does not have fails the build.
        val calls: (CarPropertyConfig<*>) -> Pair<List<Int>, Map<Int, AreaLimits>> = { c ->
            c.configArray.toList() to c.areaIdConfigs.associate { a: AreaIdConfig<*> ->
                a.areaId to AreaLimits.of(a.minValue, a.maxValue)
            }
        }
        assertNotNull(calls)
        assertEquals(VehiclePropertyIds.HVAC_TEMPERATURE_SET, CockpitTable.entry("0x15600503:0x1").propId)
    }

    @Test fun theSdkPermissionsAreTheReadersOwn() {
        val sdk = setOf(Car.PERMISSION_SPEED, Car.PERMISSION_POWERTRAIN, Car.PERMISSION_READ_DISPLAY_UNITS)
        assertEquals(sdk, CarReader.PERMISSIONS.toSet() - setOf(
            CarReader.PERMISSION_EXTERIOR_LIGHTS, CarReader.PERMISSION_CONTROL_CAR_CLIMATE,
        ))
    }

    @Test fun theSdkWritePermissionIsTheWritersOwn() {
        assertEquals(setOf(Car.PERMISSION_CONTROL_DISPLAY_UNITS), CarWriter.PERMISSIONS.toSet() - setOf(
            CarWriter.PERMISSION_VENDOR_EXTENSION, CarReader.PERMISSION_CONTROL_CAR_CLIMATE,
        ))
    }
}
