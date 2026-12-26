"""The cockpit app's constants, manifest and tree, read as text (sdv/aaos/cockpit-app/).

The app is Kotlin, built with Gradle on the PC only; hosted CI has no JDK and no Android SDK. So this file checks what
can go wrong without a build, from the text alone, with fixed regular expressions (no Kotlin parser):

- VhalIds.kt against the Python sources it copies: the six rows' names, properties and ids equal `vhal_map.ROWS`; each
  enum object equals `vhal_map.ENUMS`, code for code; every cockpit entry's key, id, area, kind, allowed codes and
  settable flag equal `cockpit_table.ENTRIES`, in order (but the speed unit's m/s, which the app does not show; the id
  through `MANAGER_ID`, `CarPropertyManager`'s id for the one entry where it is not the table's); no Kotlin source
  names `TEMP_GRID` or holds the ends of AOSP's two reference
  grids as a literal, only the model and CarReader's one line from the config build a grid, and no other source holds a
  list of three or six numbers; CarReader takes the grid from the config before the subscription and empties it on
  each new connection, on stop and when CarService is lost, and the settings screen takes the reader's. A line that
  names a constant or an entry but does not have the form the expressions read fails, so nothing is skipped silently.
- The manifest: the car permissions requested are exactly the lists below (the reads', the writes' and four held for later versions), and no network
  permission; no hardware feature is required but the automotive type; three activities: the launcher, marked
  distraction optimised, the links and updates page, marked so too, and the settings screen, not marked, the last two not
  exported and with no intent filter; no alias, service or provider (of the two receivers, the Orin's status is held by
  tests/test_sdv_aaos_app_status.py and its live record by tests/test_sdv_cockpitpush.py). The priv-app
  allowlist names the same permissions for the same package.
- The writes: the app's settable set equals the table's (the Kotlin entries' flags, the JVM test's list of keys, the
  settings screen's rows and labels), and the never-written ids equal `vhal_map.ROWS` and `vhal_map.NOT_WRITTEN`. No
  source file but CarWriter.kt names a set call of the Car API, and that one names exactly the three typed sets, each
  once, off the main thread; no file names a route to a shell (Runtime, ProcessBuilder, the car service's set and
  inject commands). Only the write model makes a write; CarWriter takes nothing else; the settings screen hands one to
  the writer from one place, run only from a button's tap.
- Reads: CarReader reads R2, R4, R5 and R6, each under its permission, and the cockpit entries by the table; the screen
  shows them only through the bridge's beat, and lights the telltale, a red triangle, by the model's `lit`, which only
  ON has.
- The screens: the settings open only while CarService says no distraction optimised screen is required, and close when
  it says one is; no text is below 24sp; every backup and transfer section excludes every domain.
- The tree: the files under cockpit-app/ are exactly the stated list, so a new source set, a Java file or a second
  manifest fails here until this file reads it too; the four build files equal the build contract's text whole; the
  five wrapper and verification files equal, by their SHA-256, the files Gradle wrote; no keystore or key by name or
  by its first bytes; text files ASCII with LF only; no Python file; the model names nothing from Android outside a
  comment.
- The README: the app's section before the cockpit agent's, its row after `orin-adb`.

What this does NOT show: that the app builds or runs (the build and the models' JVM tests run on the PC only), that a
permission name exists on a device or is the one a write needs, that a write by reflection or a raw binder call is
absent (the patterns name the Car API's calls and the shell routes only), or anything on the AVD or the Pi 5. Nothing
here is a result.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
APP = AAOS / "cockpit-app"
KT = APP / "app" / "src" / "main" / "kotlin" / "sdv" / "cockpit"
KT_TEST = APP / "app" / "src" / "test" / "kotlin" / "sdv" / "cockpit"
VHAL_IDS = KT / "VhalIds.kt"
MODEL = KT / "CockpitModel.kt"
READER = KT / "CarReader.kt"
ACTIVITY = KT / "MainActivity.kt"
WRITE_MODEL = KT / "WriteModel.kt"
WRITER = KT / "CarWriter.kt"
SETTINGS = KT / "SettingsActivity.kt"
LINKS = KT / "LinksActivity.kt"
LIVE_MODEL = KT / "LiveModel.kt"
UPDATE = KT / "UpdateActivity.kt"
UPDATE_RECEIVER = KT / "UpdateReceiver.kt"
BRIDGE_MODEL = KT / "BridgeModel.kt"
BRIDGE_RECEIVER = KT / "BridgeReceiver.kt"
WRITE_TEST = KT_TEST / "WriteModelTest.kt"
RES = APP / "app" / "src" / "main" / "res"
MANIFEST = APP / "app" / "src" / "main" / "AndroidManifest.xml"
PRIVAPP = APP / "device" / "privapp-permissions-sdv.cockpit.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import cockpit_table as ct  # noqa: E402
import vhal_map as vm  # noqa: E402
sys.dont_write_bytecode = _saved

# What the app reads and the permission each read needs (Android's VehiclePropertyIds reference; the two that are not
# in the SDK's android.car.jar, CAR_EXTERIOR_LIGHTS and CONTROL_CAR_CLIMATE, are expected to be system permissions (not
# read on an image); their names are to be read on the AVD). Nothing else may be requested.
READ_PERMISSIONS = {
    "android.car.permission.CAR_SPEED",               # R2
    "android.car.permission.CAR_POWERTRAIN",          # R4, R5
    "android.car.permission.CAR_EXTERIOR_LIGHTS",     # R6
    "android.car.permission.READ_CAR_DISPLAY_UNITS",  # the display units
    "android.car.permission.CONTROL_CAR_CLIMATE",     # HVAC_TEMPERATURE_SET, HVAC_TEMPERATURE_DISPLAY_UNITS
}
# What the settings screen's writes need (from memory of the platform's property table, not read on an image): every
# display unit but the temperature's, CONTROL_CAR_DISPLAY_UNITS with CAR_VENDOR_EXTENSION; the temperature's display
# unit and the row-1 set points, CONTROL_CAR_CLIMATE, which the reads already ask for.
WRITE_PERMISSIONS = {
    "android.car.permission.CONTROL_CAR_DISPLAY_UNITS",
    "android.car.permission.CAR_VENDOR_EXTENSION",
    "android.car.permission.CONTROL_CAR_CLIMATE",
}
# Held for later versions, used by no source yet: the system gives an updated app a privileged permission only if the
# version in the image asked for it, while normal and dangerous ones can be added by any later version.
HELD_PERMISSIONS = {
    "android.car.permission.CAR_MILEAGE",
    "android.car.permission.CAR_TIRES",
    "android.car.permission.CONTROL_CAR_DOORS",
    "android.car.permission.CAR_DRIVING_STATE",
}
PERMISSIONS = READ_PERMISSIONS | WRITE_PERMISSIONS | HELD_PERMISSIONS
NETWORK = {"android.permission.INTERNET", "android.permission.ACCESS_NETWORK_STATE",
           "android.permission.ACCESS_WIFI_STATE", "android.permission.CHANGE_NETWORK_STATE"}
SET_CALLS = re.compile(r"\b(setProperty|setIntProperty|setFloatProperty|setBooleanProperty|setPropertiesAsync"
                       r"|generateSetPropertyRequest)\b")
# A write by another route than the Car API: a process started from the app, or the car service's shell commands.
SHELL_WRITES = re.compile(r"\b(Runtime|ProcessBuilder)\b|set-property-value|inject-vhal-event")
# Gradle writes these; they are kept byte for byte and held by their SHA-256 (the
# .gitattributes lines keep the same bytes on every checkout: gradlew LF, gradlew.bat CRLF, the metadata as is).
WRAPPER_SHA256 = {
    "gradlew": "b187b4c52e749f5760afdd6fadc31b2a98ad35fb249bf0dff03b72650f320409",
    "gradlew.bat": "1d297e00bd21de3ace22b4d7f2de1f9dfa858883d66bbf7c1ccbecccec8f4f3b",
    "gradle/verification-metadata.xml": "1d14a989fb0cb2ea3c25b370952710f0b587c1601c72b44d2cb226c688141f6a",
    "gradle/wrapper/gradle-wrapper.jar": "ad16bca46cb71bb5887c546860d93992aeee35c1fdaf4a242b0a612375d937e0",
    "gradle/wrapper/gradle-wrapper.properties": "eb9bbe99457d938ce090dc9ab678a3db2e5b9f12d19453e54b138988f824321c",
}
WRAPPER = tuple(WRAPPER_SHA256)
# Every file of the app under cockpit-app/. A file beyond these fails test_the_tree_is_exactly_the_packages_files:
# extend this list and the checks that read such a file together.
FILES = set(WRAPPER) | {
    ".gitattributes", ".gitignore", "settings.gradle.kts", "build.gradle.kts", "gradle.properties",
    "app/build.gradle.kts", "app/src/main/AndroidManifest.xml",
    "app/src/main/kotlin/sdv/cockpit/VhalIds.kt", "app/src/main/kotlin/sdv/cockpit/CockpitModel.kt",
    "app/src/main/kotlin/sdv/cockpit/CarReader.kt", "app/src/main/kotlin/sdv/cockpit/MainActivity.kt",
    "app/src/main/kotlin/sdv/cockpit/WriteModel.kt", "app/src/main/kotlin/sdv/cockpit/CarWriter.kt",
    "app/src/main/kotlin/sdv/cockpit/SettingsActivity.kt", "app/src/main/kotlin/sdv/cockpit/RestoreModel.kt",
    "app/src/test/kotlin/sdv/cockpit/RestoreModelTest.kt",
    "app/src/main/kotlin/sdv/cockpit/StatusModel.kt", "app/src/main/kotlin/sdv/cockpit/StatusReceiver.kt",
    "app/src/main/kotlin/sdv/cockpit/LiveModel.kt", "app/src/main/kotlin/sdv/cockpit/LiveReceiver.kt",
    "app/src/main/kotlin/sdv/cockpit/BridgeModel.kt", "app/src/main/kotlin/sdv/cockpit/BridgeReceiver.kt",
    "app/src/main/res/drawable/hazard_triangle.xml", "app/src/main/res/xml/data_extraction_rules.xml",
    "app/src/test/kotlin/sdv/cockpit/BridgeModelTest.kt",
    "app/src/main/kotlin/sdv/cockpit/FaultRecord.kt", "app/src/main/kotlin/sdv/cockpit/FaultKeeper.kt",
    "app/src/test/kotlin/sdv/cockpit/FaultRecordTest.kt",
    "app/src/main/kotlin/sdv/cockpit/LinksActivity.kt", "app/src/main/res/layout/activity_links.xml",
    "app/src/main/res/layout/activity_main.xml", "app/src/main/res/layout/activity_settings.xml",
    "app/src/main/res/values/colors.xml", "app/src/main/res/values/strings.xml",
    "app/src/main/res/color/update_button.xml", "app/src/main/res/color/update_button_open.xml",
    "app/src/test/kotlin/sdv/cockpit/CockpitModelTest.kt", "app/src/test/kotlin/sdv/cockpit/SdkConstantsTest.kt",
    "app/src/test/kotlin/sdv/cockpit/WriteModelTest.kt", "app/src/test/kotlin/sdv/cockpit/StatusModelTest.kt",
    "app/src/test/kotlin/sdv/cockpit/LiveModelTest.kt", "app/src/test/kotlin/sdv/cockpit/UpdateModelTest.kt",
    "app/src/main/kotlin/sdv/cockpit/UpdateModel.kt", "app/src/main/kotlin/sdv/cockpit/UpdateReceiver.kt",
    "app/src/main/kotlin/sdv/cockpit/UpdateActivity.kt", "app/src/main/res/layout/activity_update.xml",
    "device/privapp-permissions-sdv.cockpit.xml",
}
# The on-device assistant's files, built only with -PcockpitAssistant=true; tests/test_sdv_aaos_assistant.py holds them.
FILES |= {
    "app/src/assistant/kotlin/sdv/cockpit/AssistantActivity.kt",
    "app/src/assistant/kotlin/sdv/cockpit/AssistantModel.kt",
    "app/src/assistant/kotlin/sdv/cockpit/AssistantState.kt",
    "app/src/assistantTest/kotlin/sdv/cockpit/AssistantModelTest.kt",
    "app/src/assistantTest/kotlin/sdv/cockpit/AssistantStateTest.kt",
    "assistant/build.gradle.kts", "assistant/src/main/AndroidManifest.xml",
    "assistant/src/main/kotlin/sdv/cockpit/assistant/Embedder.kt",
    "assistant/src/main/kotlin/sdv/cockpit/assistant/Evidence.kt",
    "assistant/src/main/kotlin/sdv/cockpit/assistant/Head.kt",
    "assistant/src/main/kotlin/sdv/cockpit/assistant/Interpreter.kt",
    "assistant/src/main/res/values/strings.xml",
    "assistant/src/main/resources/sdv/cockpit/assistant/head.txt",
    "assistant/src/test/kotlin/sdv/cockpit/assistant/InterpreterTest.kt",
    "assistant/src/test/kotlin/sdv/cockpit/assistant/ModelOnHostTest.kt",
    "assistant/src/test/kotlin/sdv/cockpit/assistant/Phrases.kt",
}
IGNORED_DIRS = {"build", ".gradle", ".kotlin"}      # the app's .gitignore keeps them out of the tree
IGNORED_FILES = {"local.properties"}                # likewise; the build takes the SDK from ANDROID_HOME

# The build contract, each file whole.
BUILD_FILES = {
    "settings.gradle.kts": """pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "cockpit-app"
include(":app")
// The on-device assistant: off unless the build is given -PcockpitAssistant=true.
if (providers.gradleProperty("cockpitAssistant").orNull == "true") include(":assistant")
""",
    "build.gradle.kts": """plugins {
    id("com.android.application") version "8.13.2" apply false
    id("org.jetbrains.kotlin.android") version "2.4.21" apply false
}
""",
    "gradle.properties": """org.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8
android.useAndroidX=false
android.nonTransitiveRClass=true
kotlin.code.style=official
org.gradle.java.installations.auto-download=false
""",
    "app/build.gradle.kts": """plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The on-device assistant, only in a build given -PcockpitAssistant=true (settings.gradle.kts).
val assistant = findProject(":assistant")

android {
    namespace = "sdv.cockpit"
    compileSdk = 35
    buildToolsVersion = "35.0.0"
    useLibrary("android.car")

    defaultConfig {
        applicationId = "sdv.cockpit"
        minSdk = 35
        targetSdk = 35
        versionCode = 1
        versionName = "0.1"
    }
    buildTypes {
        getByName("release") { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint { checkReleaseBuilds = false }
    if (assistant != null) {
        sourceSets.getByName("main") { kotlin.srcDir("src/assistant/kotlin") }
        sourceSets.getByName("test") { kotlin.srcDir("src/assistantTest/kotlin") }
    }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

dependencies {
    testImplementation("junit:junit:4.13.2")
    if (assistant != null) implementation(assistant)
}
""",
}

# CarReader's read table: the four rows the screen shows, each with its rate and the permission constants that read
# it, and the cockpit entries by the table (TEMP_SET for row 1 only).
READER_ROWS = {
    "R2_PERF_VEHICLE_SPEED_DISPLAY": ("UI_RATE", "Car.PERMISSION_SPEED"),
    "R4_GEAR_SELECTION": ("ON_CHANGE", "Car.PERMISSION_POWERTRAIN"),
    "R5_CURRENT_GEAR": ("ON_CHANGE", "Car.PERMISSION_POWERTRAIN"),
    "R6_HAZARD_LIGHTS_STATE": ("ON_CHANGE", "PERMISSION_EXTERIOR_LIGHTS"),
}
READER_ROW = re.compile(r"^            Read\(VhalRows\.(R\d_\w+), GLOBAL, (\w+), listOf\(([\w.]+)\)\),$")
READER_ENTRIES = """        ) + CockpitTable.ENTRIES.filter { it.kind != Kind.TEMP }.map { e ->
            val perms = if (e.key == "0x1140050e") {
                listOf(PERMISSION_CONTROL_CAR_CLIMATE, Car.PERMISSION_READ_DISPLAY_UNITS)
            } else {
                listOf(Car.PERMISSION_READ_DISPLAY_UNITS)
            }
            Read(e.propId, GLOBAL, ON_CHANGE, perms)
        } + Read(
            ROW1_LEFT.propId,
            intArrayOf(ROW1_LEFT.area, ROW1_RIGHT.area),
            ON_CHANGE,
            listOf(PERMISSION_CONTROL_CAR_CLIMATE),
        )
    }
}
"""
# The permission constants the reader names, and the manifest name each stands for.
PERMISSION_CONSTANTS = {
    "Car.PERMISSION_SPEED": "android.car.permission.CAR_SPEED",
    "Car.PERMISSION_POWERTRAIN": "android.car.permission.CAR_POWERTRAIN",
    "PERMISSION_EXTERIOR_LIGHTS": "android.car.permission.CAR_EXTERIOR_LIGHTS",
    "Car.PERMISSION_READ_DISPLAY_UNITS": "android.car.permission.READ_CAR_DISPLAY_UNITS",
    "PERMISSION_CONTROL_CAR_CLIMATE": "android.car.permission.CONTROL_CAR_CLIMATE",
}
# The permission constants the writer names, and the manifest name each stands for.
WRITER_CONSTANTS = {
    "Car.PERMISSION_CONTROL_DISPLAY_UNITS": "android.car.permission.CONTROL_CAR_DISPLAY_UNITS",
    "PERMISSION_VENDOR_EXTENSION": "android.car.permission.CAR_VENDOR_EXTENSION",
    "CarReader.PERMISSION_CONTROL_CAR_CLIMATE": "android.car.permission.CONTROL_CAR_CLIMATE",
}
# The writer's three sets, each line whole: the property, area and value the model planned, by the value's kind.
WRITER_SETS = (
    "            is Reading.Int32 -> m.setIntProperty(w.propId, w.area, v.value)\n",
    "            is Reading.Float32 -> m.setFloatProperty(w.propId, w.area, v.value)\n",
    "            is Reading.Bool -> m.setBooleanProperty(w.propId, w.area, v.value)\n",
)
# The settings screen's rows: each settable key, its label's string name and the Screen field it shows.
SETTINGS_ROWS = {
    "0x1140050e": ("temperature_units", "temperatureUnits"),
    "0x11400600": ("distance_units", "distanceUnits"),
    "0x11400601": ("fuel_volume_units", "fuelVolumeUnits"),
    "0x11400602": ("tire_pressure_units", "tirePressureUnits"),
    "0x11400603": ("ev_battery_units", "evBatteryUnits"),
    "0x11200604": ("fuel_consumption_units", "fuelConsumptionUnits"),
    "0x15600503:0x1": ("temperature_row1_left", "temperatureRow1Left"),
    "0x15600503:0x4": ("temperature_row1_right", "temperatureRow1Right"),
}
# The write model's two lines that make the settable set: the table's settable entries, never a forbidden id.
SETTABLE_LINES = (
    "    fun settable(entries: List<Entry>): List<Entry> = entries.filter { it.settable && it.propId !in FORBIDDEN }\n",
    "    val SETTABLE: List<Entry> = settable(CockpitTable.ENTRIES)\n",
)

OBJECT = re.compile(r"^object (\w+) \{\n(.*?)^\}", re.M | re.S)
CONST = re.compile(r"^    const val (\w+) = (0x[0-9a-f]+|\d+)$")
ENTRY = re.compile(r'^        Entry\("([^"]+)", (0x[0-9a-f]{8}), (0x[0-9a-f]+), Kind\.(ENUM|BOOL|TEMP), '
                   r"intArrayOf\(((?:0x[0-9a-f]+(?:, 0x[0-9a-f]+)*)?)\), (true|false)\),$")
# The app takes the grid from HVAC_TEMPERATURE_SET's config, so no source names TEMP_GRID or the step
# constant, and none holds the ends of the table's grid or of AOSP's other reference config (impl/current's), in tenths
# or in degrees, as a literal.
GRID_NAMES = re.compile(r"\b(TEMP_GRID|STEP_TENTHS)\b")
GRID_LITERALS = re.compile(r"(?<![\w.])(160|280|175|325|16\.0|28\.0|17\.5|32\.5)(?!\d)")
# The table's (the HAL's) id to the id the app gives CarPropertyManager, for the one entry where they differ: the SDK's
# android.car.jar (platforms/android-35/optional) gives VehiclePropertyIds.VEHICLE_SPEED_DISPLAY_UNITS as 0x11400604,
# while the emulator's `cmd car_service` names that property 0x11400605 and refuses 0x11400604. The Kotlin entry keeps
# the table's key and subscribes with the manager's id.
MANAGER_ID: Dict[int, int] = {0x11400605: 0x11400604}


def text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def objects() -> Dict[str, str]:
    """Every top-level `object Name {` ... `}` of VhalIds.kt, by name: its body."""
    return {m.group(1): m.group(2) for m in OBJECT.finditer(text(VHAL_IDS))}


def consts(body: str) -> Dict[str, int]:
    """The body's `const val NAME = number` lines; a line naming `const val` in another form fails."""
    out: Dict[str, int] = {}
    for line in body.split("\n"):
        if "const val" not in line:
            continue
        m = CONST.match(line)
        assert m, "not of the form read here: %r" % line
        assert m.group(1) not in out, "named twice: %s" % m.group(1)
        out[m.group(1)] = int(m.group(2), 0)
    return out


def kotlin_entries() -> List[Tuple[str, int, int, str, Tuple[int, ...], bool]]:
    body = objects()["CockpitTable"]
    out = []
    for line in body.split("\n"):
        if "Entry(" not in line:
            continue
        m = ENTRY.match(line)
        assert m, "not of the form read here: %r" % line
        allowed = tuple(int(x, 0) for x in m.group(5).split(", ")) if m.group(5) else ()
        out.append((m.group(1), int(m.group(2), 0), int(m.group(3), 0), m.group(4).lower(), allowed,
                    m.group(6) == "true"))
    return out


def manifest() -> ET.Element:
    return ET.parse(str(MANIFEST)).getroot()


def tree_files() -> List[Path]:
    """Every file under cockpit-app/ but in the ignored build directories and the ignored local file."""
    out = []
    for root, dirs, names in os.walk(APP):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        out += [Path(root) / n for n in sorted(names) if n not in IGNORED_FILES]
    return out


def code(p: Path) -> str:
    """A Kotlin file's text with its comments removed (no comment marker stands inside a string in these files)."""
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text(p), flags=re.S))


# --- VhalIds.kt against vhal_map.py and cockpit_table.py -------------------------------------------------------------

def test_the_rows_equal_vhal_maps_rows():
    rows = consts(objects()["VhalRows"])
    got = {}
    for name, value in rows.items():
        m = re.fullmatch(r"(R\d)_([A-Z0-9_]+)", name)
        assert m, name
        got[m.group(1)] = (m.group(2), value)
    assert got == {r.name: (r.prop, r.prop_id) for r in vm.ROWS}


def test_each_enum_equals_vhal_maps_code_for_code():
    objs = objects()
    for enum, codes in vm.ENUMS.items():
        assert consts(objs[enum]) == codes, enum


def test_the_cockpit_entries_equal_the_table_in_order():
    """All but one code: the car may hold m/s for the speed's unit and the agent reports it, the app shows no speed in it."""
    want = [(e.key, MANAGER_ID.get(e.prop_id, e.prop_id), e.area, e.kind,
             tuple(c for c in e.allowed if (e.prop_id, c) != (0x11400605, 0x01)), e.settable) for e in ct.ENTRIES]
    assert sum(len(e.allowed) for e in ct.ENTRIES) == sum(len(w[4]) for w in want) + 1
    assert kotlin_entries() == want


def test_each_kotlin_key_is_the_tables_key_of_its_id_and_area():
    hal_id = {manager: hal for hal, manager in MANAGER_ID.items()}
    for key, prop_id, area, _kind, _allowed, _settable in kotlin_entries():
        assert key == ct.key_of(hal_id.get(prop_id, prop_id), area)


def test_only_the_speed_units_take_the_managers_id_and_keep_the_tables_key():
    """MANAGER_ID holds one item, keyed by the table's VEHICLE_SPEED_DISPLAY_UNITS id, so a widened map is caught; the
    Kotlin entry of that key subscribes with the manager's id."""
    speed = [e for e in ct.ENTRIES if e.label == "VEHICLE_SPEED_DISPLAY_UNITS"]
    assert len(speed) == 1
    assert MANAGER_ID == {speed[0].prop_id: 0x11400604}
    assert [k[1] for k in kotlin_entries() if k[0] == speed[0].key] == [0x11400604]


def test_no_kotlin_source_holds_a_temperature_grid():
    mains = [p for p in tree_files() if p.suffix == ".kt" and KT in p.parents]
    assert VHAL_IDS in mains and MODEL in mains and WRITE_MODEL in mains
    for p in mains:
        assert not GRID_NAMES.search(code(p)), p
        assert not GRID_LITERALS.search(code(p)), (p, GRID_LITERALS.findall(code(p)))
    assert ct.TEMP_GRID[:2] == (175, 325)       # the table's ends are among the literals above


def test_the_grid_literal_pattern_finds_each_form():
    for found in ("intArrayOf(160, 280, 5)", "lo = 175", "(325)", "16.0f", "x == 28.0", "17.5F", "[32.5]"):
        assert GRID_LITERALS.search(found), found
    for not_found in ("0x15600503", "1600", "2800", "116.0", "16.05", "R.id.x1750", "v1.175"):
        assert not GRID_LITERALS.search(not_found), not_found


# The reader's grid, word for word: taken from HVAC_TEMPERATURE_SET's config in readable(), before the subscription;
# built by the model alone; none when reading the config throws, so the set points are still read.
READER_GRID_LINE = "            if (r.propId == ROW1_LEFT.propId) grids = gridsOf(config, r.areas)\n"
READER_GRIDS_OF = """    private fun gridsOf(config: CarPropertyConfig<*>, areas: IntArray): Map<Int, TempGrid> = try {
        val limits = config.areaIdConfigs.associate { it.areaId to AreaLimits.of(it.minValue, it.maxValue) }
        TempGrid.byArea(config.configArray.toList(), limits, areas)
    } catch (e: RuntimeException) {
        emptyMap()
    }
"""
GRID_CALL = re.compile(r"\b(?:TempGrid|AreaLimits)\s*\.\s*(\w+)\s*\(|\b(?:TempGrid|AreaLimits)\s*\(")
NUMBER = r"[-+]?\(*\s*(?:0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][-+]?\d+)?)[fFL]?"
NUMERIC_ARG = re.compile(r"^%s(?:\s*[-+*/%%]\s*%s)*\s*\)*$" % (NUMBER, NUMBER))
LIST_CALL = re.compile(r"\b(?:listOf|mutableListOf|arrayListOf|arrayOf|intArrayOf|longArrayOf|floatArrayOf"
                       r"|doubleArrayOf)"
                       r"\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")


def numeric_lists(src: str) -> List[str]:
    """Each list or array call in src whose arguments are three or six numeric expressions (a literal, or literals
    joined by arithmetic)."""
    out = []
    for m in LIST_CALL.finditer(src):
        args = [a.strip() for a in m.group(1).split(",") if a.strip()]
        if len(args) in (3, 6) and all(NUMERIC_ARG.match(a) for a in args):
            out.append(m.group(0))
    return out


def body_of(src: str, head: str) -> str:
    """The body of the function whose first line is head, up to its closing brace at four spaces."""
    return src.split(head, 1)[1].split("\n    }\n", 1)[0]


def test_the_reader_takes_the_grid_from_the_config_once_per_connection_and_no_source_makes_one():
    src = code(READER)
    readable = body_of(src, "    private fun readable(m: CarPropertyManager, r: Read): Boolean {\n")
    assert src.count(READER_GRID_LINE) == 1 and READER_GRID_LINE in readable
    got = readable.index("            val config = m.getCarPropertyConfig(r.propId) ?: return false\n")
    assert got < readable.index(READER_GRID_LINE) < readable.index("            m.subscribePropertyEvents(")
    assert src.count(READER_GRIDS_OF) == 1
    assert src.count("gridsOf(") == 2                                      # its definition and the one call
    # grids is set in four places: the config's line, and emptied first on subscribe, and on stop and lost
    assert "    var grids: Map<Int, TempGrid> = emptyMap()\n        private set\n" in src
    sets = re.findall(r"(?<![\w.])grids = (.*)$", src, re.M)
    assert sorted(sets) == sorted(["gridsOf(config, r.areas)"] + ["emptyMap()"] * 3), sets
    subscribe = body_of(src, "    private fun subscribe(c: Car) {\n")
    assert subscribe.startswith("        val m = c.getCarManager(CarPropertyManager::class.java)\n        manager = m\n"
                                "        grids = emptyMap()\n")
    stop = body_of(src, "    fun stop() {\n")
    assert "        manager = null\n        grids = emptyMap()\n" in stop
    lost = body_of(src, "    private fun lost() {\n")
    assert lost.startswith("        manager = null\n        grids = emptyMap()\n")
    # only the model builds a grid or limits, and the reader once, in gridsOf; no source but the model holds a list
    # of three or six numbers (the Entry lines, held to the table above, are left out)
    mains = [p for p in tree_files() if p.suffix == ".kt" and KT in p.parents]
    assert READER in mains and SETTINGS in mains and MODEL in mains
    for p in mains:
        if p == MODEL:
            continue
        calls = [m.group(0) for m in GRID_CALL.finditer(code(p))]
        assert calls == (["AreaLimits.of(", "TempGrid.byArea("] if p == READER else []), (p, calls)
        lines = [ln for ln in code(p).split("\n") if not (p == VHAL_IDS and ENTRY.match(ln))]
        assert numeric_lists("\n".join(lines)) == [], (p, numeric_lists("\n".join(lines)))
    # the settings screen shows and plans by the reader's grid, taken on each change
    s = code(SETTINGS)
    assert re.findall(r"(?<![\w.])grids = (.*)$", s, re.M) == ["reader.grids"]
    assert "            grids = reader.grids\n            show(CockpitModel.screen(r, grids))\n" in s
    assert s.count("CockpitModel.screen(") == 2 and "show(CockpitModel.screen(emptyMap(), emptyMap()))" in s


def test_the_numeric_list_pattern_finds_each_form():
    for found in ("listOf(160, 280, 5)", "intArrayOf(16 * 10, 28 * 10, 5)", "listOf(0xa0, 0x118, 5)",
                  "listOf(1_60, 2_80, 5)", "floatArrayOf(16f, 28.00f, 0.5f)", "listOf(1.6e1f, 2.8e1f, 5)",
                  "arrayOf(150, 300, 5, 590, 860, 9)", "listOf(-(10), 20, 5)"):
        assert numeric_lists(found) == [found], found
    for not_found in ("listOf(3, 6)", "intArrayOf(0x70, 0x71)", "listOf(a, 2, 3)", "intArrayOf(ROW1_LEFT.area, 1, 2)",
                      "listOf(1, 2, 3, 4)", "listOf(IMAGE_ID, SCENARIO, RESULT)"):
        assert numeric_lists(not_found) == [], not_found


def test_the_not_written_ids_equal_vhal_maps():
    assert consts(objects()["NotWritten"]) == vm.NOT_WRITTEN


def test_a_changed_or_misshapen_line_is_caught():
    """The readers above fail on a value that differs and on a line they cannot read, never skip it."""
    good = objects()["VhalRows"]
    bad = good.replace("0x11600208", "0x11600209", 1)
    assert bad != good and consts(bad) != consts(good)
    with pytest.raises(AssertionError):
        consts(good + "\n    const val R7_X = 12L")
    assert not ENTRY.match('        Entry("0x11400605", 0x11400605, 0x0, Kind.ENUM, intArrayOf(0x01, 0x90), true)')


# --- the manifest and the priv-app allowlist -------------------------------------------------------------------------

def test_the_manifest_requests_exactly_the_car_permissions_the_reads_and_writes_need():
    names = [e.get(ANDROID + "name") for e in manifest().iter("uses-permission")]
    assert len(names) == len(set(names))
    assert set(names) == PERMISSIONS
    assert not list(manifest().iter("uses-permission-sdk-23"))


def test_the_application_keeps_no_backup_and_does_not_require_the_car_library():
    """The backup flag, the rules for a transfer to another device, and the library's required flag."""
    app = manifest().find("application")
    assert app is not None and app.get(ANDROID + "allowBackup") == "false"
    assert app.get(ANDROID + "dataExtractionRules") == "@xml/data_extraction_rules"
    rules = ET.parse(str(RES / "xml" / "data_extraction_rules.xml")).getroot()
    assert rules.tag == "data-extraction-rules" and [m.tag for m in rules] == ["cloud-backup", "device-transfer"]
    domains = {d + k for d in ("", "device_") for k in ("root", "file", "database", "sharedpref")} | {"external"}
    for mode in rules:
        assert {r.tag for r in mode} == {"exclude"} and {r.get("path") for r in mode} == {"."}, mode.tag
        assert sorted(str(r.get("domain")) for r in mode) == sorted(domains), mode.tag
    libs = [(u.get(ANDROID + "name"), u.get(ANDROID + "required")) for u in app.iter("uses-library")]
    assert libs == [("android.car", "false")]


def test_the_manifest_requests_no_network_permission():
    names = {e.get(ANDROID + "name") for e in manifest().iter() if e.tag.startswith("uses-permission")}
    assert not names & NETWORK
    assert not any("NETWORK" in (n or "") or "INTERNET" in (n or "") for n in names)


def test_no_hardware_feature_is_required_but_the_automotive_type():
    for e in manifest().iter("uses-feature"):
        if e.get(ANDROID + "required") != "false":
            assert e.get(ANDROID + "name") == "android.hardware.type.automotive"


def test_the_launcher_and_the_links_page_are_distraction_optimised_and_the_settings_screen_is_not():
    """The launcher and the links and updates page are marked distraction optimised; the page is not exported. The
    settings screen and the update page are not exported, have no intent filter and are not marked so."""
    acts = {a.get(ANDROID + "name"): a for a in manifest().iter("activity")}
    assert len(list(manifest().iter("activity"))) == 4 and set(acts) == {
        ".MainActivity", ".SettingsActivity", ".LinksActivity", ".UpdateActivity"}
    for name in (".SettingsActivity", ".UpdateActivity"):
        assert acts[name].get(ANDROID + "exported") == "false"
        assert not acts[name].findall("intent-filter") and not acts[name].findall("meta-data")
    links = acts[".LinksActivity"]
    assert links.get(ANDROID + "exported") == "false" and not links.findall("intent-filter")
    assert [(m.get(ANDROID + "name"), m.get(ANDROID + "value")) for m in links.findall("meta-data")] == [
        ("distractionOptimized", "true")]
    act = acts[".MainActivity"]
    filters = act.findall("intent-filter")
    actions = {a.get(ANDROID + "name") for f in filters for a in f.findall("action")}
    cats = {c.get(ANDROID + "name") for f in filters for c in f.findall("category")}
    assert "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in cats
    meta = {m.get(ANDROID + "name"): m.get(ANDROID + "value") for m in act.findall("meta-data")}
    assert meta.get("distractionOptimized") == "true"
    assert act.get(ANDROID + "exported") == "true"
    assert ANDROID + "sharedUserId" not in manifest().attrib
    for other in ("activity-alias", "service", "provider"):
        assert not list(manifest().iter(other)), other
    assert [r.get(ANDROID + "name") for r in manifest().iter("receiver")] == [".StatusReceiver", ".LiveReceiver", ".UpdateReceiver"]


def test_the_privapp_allowlist_names_the_same_permissions_for_the_package():
    root = ET.parse(str(PRIVAPP)).getroot()
    assert root.tag == "permissions"
    blocks = root.findall("privapp-permissions")
    assert len(blocks) == 1 and blocks[0].get("package") == "sdv.cockpit"
    names = [p.get("name") for p in blocks[0].findall("permission")]
    assert len(names) == len(set(names)) and set(names) == PERMISSIONS
    assert not blocks[0].findall("deny-permission")


def test_the_application_id_is_the_allowlists_package():
    build = text(APP / "app" / "build.gradle.kts")
    assert 'applicationId = "sdv.cockpit"' in build and 'namespace = "sdv.cockpit"' in build
    assert "applicationIdSuffix" not in build and build == BUILD_FILES["app/build.gradle.kts"]


# --- the writes ------------------------------------------------------------------------------------------------------

def test_no_set_call_outside_the_writer_and_no_shell_route_anywhere():
    """Every source file (the tree is the stated list, so every one is Kotlin or Gradle's Kotlin script); in the writer,
    exactly the three typed sets, each once, each line whole."""
    files = [p for p in tree_files() if p.suffix in (".kt", ".kts", ".java")]
    assert VHAL_IDS in files and READER in files and WRITER in files
    for p in files:
        assert not SHELL_WRITES.search(text(p)), p
        if p != WRITER:
            assert not SET_CALLS.search(text(p)), p
    assert sorted(SET_CALLS.findall(code(WRITER))) == ["setBooleanProperty", "setFloatProperty", "setIntProperty"]
    assert sorted(SET_CALLS.findall(text(WRITER))) == ["setBooleanProperty", "setFloatProperty", "setIntProperty"]
    for line in WRITER_SETS:
        assert line in text(WRITER), line


def test_the_apps_settable_set_equals_the_tables():
    """The Kotlin entries' flags, the model's two lines, and the JVM test's list (which the JVM test holds the model's
    SETTABLE to) all give cockpit_table's settable keys, in its order."""
    want = [e.key for e in ct.ENTRIES if e.settable]
    assert [k for k, _i, _a, _kind, _al, settable in kotlin_entries() if settable] == want
    model = text(WRITE_MODEL)
    for line in SETTABLE_LINES:
        assert line in model, line
    listed = re.search(r"    private val tableSettable = listOf\(\n(.*?)\n    \)\n", text(WRITE_TEST), re.S)
    assert listed
    assert re.findall(r'"([^"]*)"', listed.group(1)) == want
    assert "        assertEquals(tableSettable, WriteModel.SETTABLE.map { it.key })\n" in text(WRITE_TEST)


def test_the_never_written_ids_are_the_bridge_rows_and_not_written():
    """The model's FORBIDDEN names each of R1-R6 and vhal_map.NOT_WRITTEN once and nothing else, and none of
    them is in the table."""
    block = re.search(r"    val FORBIDDEN: Set<Int> = setOf\(\n(.*?)\n    \)\n", text(WRITE_MODEL), re.S)
    assert block
    names = [ln.strip().rstrip(",") for ln in block.group(1).split("\n")]
    objs = objects()
    ids = []
    for name in names:
        m = re.fullmatch(r"(VhalRows|NotWritten)\.(\w+)", name)
        assert m, name
        ids.append(consts(objs[m.group(1)])[m.group(2)])
    want = {r.prop_id for r in vm.ROWS} | set(vm.NOT_WRITTEN.values())
    assert len(ids) == len(set(ids)) == len(want) and set(ids) == want
    assert not want & {e.prop_id for e in ct.ENTRIES}


def test_only_the_model_makes_a_write_and_the_writer_takes_nothing_else():
    """WriteResult.Set is made in WriteModel.kt only (once), and CarWriter's one write takes a WriteResult.Set."""
    mains = [p for p in tree_files() if p.suffix == ".kt" and KT in p.parents]
    assert WRITE_MODEL in mains and WRITER in mains and SETTINGS in mains
    for p in mains:
        made = len(re.findall(r"(?<![\w.])(?:WriteResult\.)?Set\(", code(p)))
        if p == WRITE_MODEL:
            assert code(p).count("WriteResult.Set(") == 1 and made == 2, made     # the class line and the one return
        else:
            assert made == 0, p
    w = code(WRITER)
    assert w.count("fun write(") == 1 and "    fun write(w: WriteResult.Set) {\n" in w


REQUEST_BODY = """        when (r) {
            is WriteResult.Set -> {
                status.setText(R.string.write_asked)
                writer.write(r)
            }
            is WriteResult.Refused -> status.setText(refusalText(r.why))
        }"""
TAP_LINES = (
    "            lower.setOnClickListener { request(WriteModel.step(e.key, readings[at], -1, grids)) }\n",
    "            raise.setOnClickListener { request(WriteModel.step(e.key, readings[at], 1, grids)) }\n",
    "                b.setOnClickListener { request(WriteModel.plan(e.key, choice, grids)) }\n",
)


def test_a_write_is_made_only_on_a_tap():
    """The settings screen hands a planned write to the writer in one place, request(), and calls request() only from a
    button's click listener: never at create, start or resume. No other file names the writer."""
    src = code(SETTINGS)
    assert src.count("writer.write(") == 1 and src.count("CarWriter(") == 1
    body = src.split("    private fun request(r: WriteResult) {\n", 1)[1].split("\n    }\n", 1)[0]
    assert "writer.write(r)" in body
    calls = [ln for ln in src.split("\n") if "request(" in ln and "fun request(" not in ln]
    assert len(calls) == 3 and all(".setOnClickListener { request(WriteModel." in ln for ln in calls), calls
    for p in (ACTIVITY, READER, MODEL, VHAL_IDS, WRITE_MODEL):
        assert "CarWriter" not in code(p) and "write(" not in code(p), p
    # the screen shows the read-back value, never the requested one: request() sets the status line only, from the
    # model's refusal or the "asked" text, and the value rows are set in show() alone (from the readings' screen)
    assert body == REQUEST_BODY
    assert "status.text =" not in src
    assert "        for ((key, view) in values) view.text = FIELDS.getValue(key)(s)\n" in src
    assert src.count(".text = ") == 3 and src.count("status.setText(") == 3
    # each button steps or plans from its own row: the set point's own (property, area) read-back, its own key
    for line in TAP_LINES:
        assert line in src, line
    assert "            val at = PropKey(e.propId, e.area)\n" in src
    # one row per settable entry, added in one place; nothing clicks a button for the user
    assert src.count("rows.addView(") == 1
    for p in tree_files():
        if p.suffix == ".kt":
            assert "performClick" not in code(p), p


def test_the_writer_sets_off_the_main_thread_and_reports_on_it():
    w = code(WRITER)
    assert "    private val worker: ExecutorService = Executors.newSingleThreadExecutor()\n" in w
    body = w.split("        worker.execute {\n", 1)[1].split("\n        }\n", 1)[0]
    assert "set(m, w)" in body and "main.post { done(ok) }" in body
    assert w.count("set(m, w)") == 1 and w.count("worker.execute {") == 1
    # any exception from the set is a failure (the worker must not end with done() uncalled), and no manager is one too
    assert "            } catch (e: Exception) {\n                false\n" in body
    assert "        if (m == null) {\n            done(false)\n            return\n" in w


def test_no_write_is_made_or_altered_outside_the_model():
    """No Kotlin file makes a WriteResult.Set but the model's two lines (a qualified name, an alias import or a copy()
    would let a tap or the writer name another property), the three taps are the lines above and nothing else calls
    request(), nothing clicks a button for the user, and the screen overrides no callback but the four and the look at the
    restore's setting."""
    mains = [p for p in tree_files() if p.suffix == ".kt" and KT in p.parents]
    for p in mains:
        src = code(p)
        assert len(re.findall(r"(?<!\w)Set\(", src)) == (2 if p == WRITE_MODEL else 0), p
        assert ".copy(" not in src and not re.search(r"^import .* as ", src, re.M), p
    src = code(SETTINGS)
    for line in TAP_LINES:
        assert line in src, line
    assert len(re.findall(r"\brequest\b", src)) == 4          # its definition and the three taps
    assert "performClick" not in src and "callOnClick" not in src
    assert sorted(re.findall(r"override fun (\w+)\(", src)) == ["onChange", "onCreate", "onDestroy", "onStart", "onStop"]


def test_the_status_and_the_rows_say_what_happened():
    """A set that threw or had no manager is a failure, never 'taken'; the status text follows the writer's answer; a
    refusal shows its own text; the rows are set from the readings in show() alone."""
    w = code(WRITER)
    assert "        if (m == null) {\n            done(false)\n            return\n        }\n" in w
    assert ("            val ok = try {\n                set(m, w)\n            } catch (e: Exception) {\n"
            "                false\n            }\n") in w
    assert "            Reading.Unavailable -> return false\n" in w and w.count("true") == 1
    src = code(SETTINGS)
    body = src.split("    private fun request(r: WriteResult) {\n", 1)[1].split("\n    }\n", 1)[0]
    assert body == REQUEST_BODY
    assert "            if (!isDestroyed) status.setText(if (ok) R.string.write_taken else R.string.write_failed)\n" in src
    assert src.count(".text = ") == 3 and src.count("status.setText(") == 3
    assert "        for ((key, view) in values) view.text = FIELDS.getValue(key)(s)\n" in src


def test_the_writers_permission_constants_are_the_manifests():
    writer = text(WRITER)
    assert '        const val PERMISSION_VENDOR_EXTENSION = "android.car.permission.CAR_VENDOR_EXTENSION"\n' in writer
    listed = re.search(r"val PERMISSIONS: List<String> = listOf\(\n(.*?)\n        \)", writer, re.S)
    assert listed
    names = [ln.strip().rstrip(",") for ln in listed.group(1).split("\n")]
    assert len(names) == len(WRITE_PERMISSIONS) and {WRITER_CONSTANTS[c] for c in names} == WRITE_PERMISSIONS


def test_the_settings_screen_has_a_row_for_each_settable_entry_and_no_other():
    """The speed units and the row-2 set points have no row, so no control: only the table's settable entries are written."""
    src = code(SETTINGS)
    assert "        for (e in WriteModel.SETTABLE) rows.addView(row(e))\n" in src
    assert set(SETTINGS_ROWS) == {e.key for e in ct.ENTRIES if e.settable}
    labels = re.findall(r'^            "([^"]+)" to R\.string\.(\w+),$', src, re.M)
    fields = re.findall(r'^            "([^"]+)" to Screen::(\w+),$', src, re.M)
    assert dict(labels) == {k: v[0] for k, v in SETTINGS_ROWS.items()} and len(labels) == len(SETTINGS_ROWS)
    assert dict(fields) == {k: v[1] for k, v in SETTINGS_ROWS.items()} and len(fields) == len(SETTINGS_ROWS)
    strings = {s.get("name") for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert {v[0] for v in SETTINGS_ROWS.values()} <= strings


def test_the_settings_screen_reads_while_shown_and_its_buttons_are_its_own_entrys():
    """Each line whole: a dropped start or stop leaves the rows without values or a subscription behind, a dropped
    `readings = r` refuses every step, and a label of another entry would name a value the tap does not write."""
    src = code(SETTINGS)
    for body in ("    override fun onStart() {\n        super.onStart()\n        reader.start()\n",
                 "        reader.stop()\n        super.onStop()\n    }\n",
                 "    override fun onDestroy() {\n        writer.close()\n        super.onDestroy()\n    }\n",
                 "        reader = CarReader(this) { r ->\n            readings = r\n",
                 "        writer = CarWriter({ reader.propertyManagerToWrite }) { ok ->\n",
                 "            for (choice in WriteModel.choices(e)) {\n"
                 "                val b = button(CockpitModel.unitText(e, choice))\n"
                 "                b.setOnClickListener { request(WriteModel.plan(e.key, choice, grids)) }\n"):
        assert body in src, body
    assert "val propertyManager: CarPropertyManager? get() = manager\n" in code(READER)


def test_the_settings_screen_says_that_saved_settings_are_not_yet_restored_and_follows_it():
    """The line stands in the layout, so it shows before anything is read; the setting is the one the board's script writes."""
    src = code(SETTINGS)
    start, stop = src.index("override fun onStart()"), src.index("override fun onStop()")
    assert "registerContentObserver(Settings.Global.getUriFor(RestoreModel.SETTING), false, restore)" in src[start:stop]
    assert "        showRestore()\n" in src[start:stop] and "unregisterContentObserver(restore)" in src[stop:]
    assert "override fun onChange(selfChange: Boolean) = showRestore()" in src
    layout = (APP / "app" / "src" / "main" / "res" / "layout" / "activity_settings.xml").read_text(encoding="utf-8")
    assert layout.count("@string/not_restored") == 1 and "visibility" not in layout
    script = (REPO / "sdv" / "aaos" / "device" / "car_units_persist.sh").read_text(encoding="utf-8")
    model = (KT / "RestoreModel.kt").read_text(encoding="utf-8")
    assert re.search(r"^APP_MARK=(\S+)$", script, re.M).group(1) == re.search(r'const val SETTING = "([^"]+)"', model).group(1)


def test_the_main_screen_opens_the_three_other_screens_and_writes_nothing():
    act = code(ACTIVITY)
    assert "startActivity(Intent(this, SettingsActivity::class.java))" in act
    assert "startActivity(Intent(this, LinksActivity::class.java))" in act
    assert act.count("setOnClickListener") == 3
    for screen in ("SettingsActivity", "LinksActivity", "UpdateActivity"):
        assert re.search(r"setOnClickListener \{[^}]*startActivity\(Intent\(this, %s::class\.java\)\)" % screen, act), \
            "only a tap opens it"
    assert act.count("startActivity(") == 3
    assert code(LINKS).count("setOnClickListener") == 1 and "setOnClickListener { finish() }" in code(LINKS)


def test_the_warning_shows_only_while_the_live_model_says_so_and_both_screens_look_again():
    act = code(ACTIVITY)
    assert "overspeed.visibility = if (s.overspeed == Live.YES) View.VISIBLE else View.GONE" in act
    assert "LiveStore.screen(CockpitModel.speedUnit(shown()))" in act
    assert "LiveStore.screen(speedUnit)" in code(LINKS) and "speedUnit = CockpitModel.speedUnit(readings)" in code(LINKS)
    for src in (act, code(LINKS)):
        assert "LiveStore.listen(live)" in src and "LiveStore.unlisten(live)" in src
        assert ".postDelayed(this, " in src and ".removeCallbacks(tick)" in src


# --- reads -----------------------------------------------------------------------------------------------------------


def test_the_set_call_pattern_finds_each_form():
    for call in ("mgr.setProperty(", "setIntProperty(a, b, c)", "setFloatProperty(", "setBooleanProperty(",
                 "setPropertiesAsync(", "generateSetPropertyRequest("):
        assert SET_CALLS.search(call), call
    assert not SET_CALLS.search("subscribePropertyEvents(id, rate, cb)")
    for route in ("Runtime.getRuntime().exec(cmd)", "ProcessBuilder(args).start()",
                  '"cmd", "car_service", "set-property-value"', '"cmd", "car_service", "inject-vhal-event"'):
        assert SHELL_WRITES.search(route), route
    assert not SHELL_WRITES.search("} catch (e: RuntimeException) {")


def test_the_reader_reads_the_four_rows_each_under_its_permission():
    body = text(READER).split("        private val READS: List<Read> = listOf(\n", 1)[1]
    head, tail = body.split("        ) + CockpitTable.ENTRIES", 1)
    rows = {}
    for line in head.rstrip("\n").split("\n"):
        m = READER_ROW.match(line)
        assert m, "not of the form read here: %r" % line
        assert m.group(1) not in rows, m.group(1)
        rows[m.group(1)] = (m.group(2), m.group(3))
    assert rows == READER_ROWS
    assert "        ) + CockpitTable.ENTRIES" + tail == READER_ENTRIES


def test_the_readers_permission_constants_are_the_manifests():
    reader = text(READER)
    for const, name in PERMISSION_CONSTANTS.items():
        if not const.startswith("Car."):
            assert '        const val %s = "%s"\n' % (const, name) in reader, const
    listed = re.search(r"val PERMISSIONS: List<String> = listOf\(\n(.*?)\n        \)", reader, re.S)
    assert listed
    consts = [ln.strip().rstrip(",") for ln in listed.group(1).split("\n")]
    assert {PERMISSION_CONSTANTS[c] for c in consts} == READ_PERMISSIONS and len(consts) == len(READ_PERMISSIONS)


def test_the_screen_lights_the_telltale_by_the_models_lit():
    activity = code(ACTIVITY)
    assert "telltale.visibility = if (s.hazard.lit) View.VISIBLE else View.INVISIBLE" in activity
    assert activity.count("telltale.visibility = ") == 1
    assert "    val lit: Boolean get() = this == ON\n" in text(MODEL)
    # unlit there is nothing: an image with no word, hidden until the first value; a missing value is named beside it
    image = [v for v in views("activity_main.xml") if v.get(ANDROID + "id") == "@+id/hazard_telltale"]
    assert [v.tag for v in image] == ["ImageView"] and image[0].get(ANDROID + "visibility") == "invisible"
    assert "            Telltale.ON, Telltale.OFF -> null\n" in text(ACTIVITY)


def test_the_hazard_telltale_is_a_red_triangle_in_a_triangle():
    """The form and colour only; how the symbol of UN R121 is drawn is seen on a screen, not here."""
    path = ET.parse(str(RES / "drawable" / "hazard_triangle.xml")).getroot().findall("path")
    assert len(path) == 1 and path[0].get(ANDROID + "strokeColor") == "@color/hazard"
    corners = [[tuple(map(int, p.split(","))) for p in re.findall(r"\d+,\d+", part)]
               for part in str(path[0].get(ANDROID + "pathData")).split("Z") if part.strip()]
    assert [len(c) for c in corners] == [3, 3]
    (x0, y0), (x1, y1) = [(min(x for x, _ in c), min(y for _, y in c)) for c in corners]
    (a0, b0), (a1, b1) = [(max(x for x, _ in c), max(y for _, y in c)) for c in corners]
    assert x0 < x1 < a1 < a0 and y0 < y1 < b1 < b0
    colour = {c.get("name"): c.text for c in ET.parse(str(RES / "values" / "colors.xml")).getroot()}["hazard"]
    m = re.fullmatch(r"#FF([0-9A-F]{2})([0-9A-F]{2})([0-9A-F]{2})", colour or "")
    assert m and int(m.group(1), 16) > 0xE0 and max(int(m.group(2), 16), int(m.group(3), 16)) < 0x50


# --- the bridge's rows, the restrictions and the text size -----------------------------------------------------------

def test_the_main_screen_shows_the_cars_values_only_through_the_bridges_beat():
    act = code(ACTIVITY)
    assert act.count("CockpitModel.screen(BridgeStore.live(shown()), reader.grids)") == 1
    assert act.count("CockpitModel.screen(") == 2 and act.count("showCar()") == 5      # the beat, its end, the tick, the reader
    start, stop = act.split("fun onStart()", 1)[1].split("fun onStop()", 1)
    assert "bridge.register(this)" in start and "unregisterReceiver(bridge)" in stop
    # a return shows the rows from before, taken before the reader forgets them, while CarService connects
    assert "BridgeModel.returned(readings, before, leftBeat, leftAt, SystemClock.elapsedRealtime())" in act
    assert stop.index("before = shown()") < stop.index("leftAt = SystemClock.elapsedRealtime()") < stop.index("reader.stop()")
    # a beat that nothing follows ends at its own time, not at the next tick
    assert "BridgeStore.leftMs()?.let { overspeed.postDelayed(expiry, it + 1) }" in act and "Runnable { showCar() }" in act
    assert "overspeed.removeCallbacks(expiry)" in stop
    assert ("            showCar()\n            showLive()\n            showUpdate()\n            "
            "showApp()\n            overspeed.postDelayed(this, ") in act


def test_the_beats_receiver_is_not_exported_and_lives_only_while_the_screen_is_shown():
    src = code(BRIDGE_RECEIVER)
    assert src.count("registerReceiver(") == 1
    assert ("context.registerReceiver(this, IntentFilter(BridgeChannel.ACTION), Context.RECEIVER_NOT_EXPORTED)") in src
    assert "if (intent.action != BridgeChannel.ACTION) return" in src
    assert src.count("Extra") == 3 and "intent.getStringExtra(BridgeChannel.ROWS)" in src
    assert "intent.getLongExtra(BridgeChannel.UNTIL, -1)" in src
    assert "SystemClock.elapsedRealtime()" in src and "currentTimeMillis" not in src
    for p in sorted(KT.glob("*.kt")):
        assert p == BRIDGE_RECEIVER or "registerReceiver(" not in code(p).replace("unregisterReceiver(", ""), p.name


def test_the_links_page_names_the_bridge_and_the_push_apart():
    """The two are two programs' links: the values can have stopped while the push still sends."""
    src = code(LINKS)
    assert '"bridge" to when (b.state) {' in src and "val b = BridgeStore.link()" in src
    start, stop = src.split("fun onStart()", 1)[1].split("fun onStop()", 1)
    assert "bridge.register(this)" in start and "unregisterReceiver(bridge)" in stop
    names = {s.get("name"): s.text for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert (names["link_bridge"], names["link_orin"]) == ("Vehicle values", "Orin status link")
    ids = [str(v.get(ANDROID + "id")) for v in views("activity_links.xml") if v.get(ANDROID + "id")]
    assert ids.index("@+id/link_bridge_value") < ids.index("@+id/link_orin_value")


def test_the_locked_button_says_why():
    act = code(ACTIVITY)
    assert "if (reader.restricted == true) R.string.settings_driving else R.string.settings_unknown" in act
    assert act.count('settingsLocked.text = ""') == 1                                    # not locked, or not said yet
    names = {s.get("name"): s.text for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert "while driving" in str(names["settings_driving"]) and "not known" in str(names["settings_unknown"])
    ids = [str(v.get(ANDROID + "id")) for v in views("activity_main.xml") if v.get(ANDROID + "id")]
    assert ids.index("@+id/settings_locked") == ids.index("@+id/open_update") + 1 == ids.index("@+id/open_settings") + 2


def test_the_screens_that_write_open_only_when_the_car_asks_for_no_optimised_screen():
    reader, act = code(READER), code(ACTIVITY)
    assert "c.getCarManager(Car.CAR_UX_RESTRICTION_SERVICE) as? CarUxRestrictionsManager" in reader
    assert "tell(m?.currentCarUxRestrictions)" in reader and "m?.registerListener { r ->" in reader
    assert "said = r?.isRequiresDistractionOptimization" in reader and "onRestricted(restricted)" in reader
    # judged with the gear, again when only the gear changes
    assert reader.count("restricted = CockpitModel.restriction(said, readings[GEAR])") == 1
    assert "if (key == GEAR && CockpitModel.restriction(said, r) != restricted) weigh()" in reader
    for fun in ("fun stop()", "private fun lost()"):                 # not known without a connection: locked
        assert "tell(null)" in reader.split(fun, 1)[1].split("\n    }\n", 1)[0], fun
    told = act.split("reader.onRestricted = {\n", 1)[1].split("\n        }\n", 1)[0]
    for button in ("openSettings", "openUpdate"):
        assert "%s.isEnabled = CockpitModel.mayOpenSettings(it)" % button in told
        assert "%s.isEnabled = CockpitModel.mayOpenSettings(null)" % button in act
    # an open one closes when the car says so or its state stays unknown, and writes only through the manager that is
    # null unless the car has said that it may (CockpitModel.mustClose and mayWrite, held by the JVM tests)
    assistant = code(APP / "app" / "src" / "assistant" / "kotlin" / "sdv" / "cockpit" / "AssistantActivity.kt")
    for src in (code(SETTINGS), assistant):
        assert src.count("reader.onLocked = { finish() }") == 1 and "onRestricted" not in src
        assert src.count("propertyManager") == src.count("CarWriter({ reader.propertyManagerToWrite })") == 1
    assert "get() = if (CockpitModel.mayWrite(restricted)) manager else null" in reader
    assert "if (CockpitModel.mustClose(restricted, unknownMs)) onLocked()" in reader
    # the time without a known state starts with the connecting, is ended by a known one and by stop(), and by no lost()
    start = reader.split("fun start()", 1)[1].split("\n    }\n", 1)[0]
    assert start.index("unknownFromNow()") < start.index("Car.createCar(")
    stop = reader.split("fun stop()", 1)[1].split("\n    }\n", 1)[0]
    assert stop.index("tell(null)") < stop.index("known()")
    assert "known()" not in reader.split("private fun lost()", 1)[1].split("\n    }\n", 1)[0]
    assert "if (restricted == null) unknownFromNow() else known()" in reader and "if (unknownSince != null) return" in reader
    assert "handler.postDelayed(unknownTooLong, CockpitModel.UNKNOWN_MAX_MS)" in reader
    assert code(UPDATE).count("reader.onLocked = { finish() }") == 1 and "reader.onRestricted = { mayAnswer(it) }" in code(UPDATE)
    assert "if (!CockpitModel.mayWrite(reader.restricted)) return" in code(UPDATE).split("private fun answer(", 1)[1].split("\n    }\n", 1)[0]


def views(layout):
    return list(ET.parse(str(RES / "layout" / layout)).getroot().iter())


def test_every_text_is_at_least_24_and_no_label_touches_its_value():
    """24dp is the least text size of Google's design guidance for cars; at the default font scale one sp is one dp."""
    for name in ("activity_main.xml", "activity_settings.xml", "activity_links.xml", "activity_update.xml"):
        texts = [v for v in views(name) if v.tag in ("TextView", "Button")]
        sizes = [re.fullmatch(r"(\d+)sp", v.get(ANDROID + "textSize") or "") for v in texts]
        assert texts and all(m and int(m.group(1)) >= 24 for m in sizes), name
        for row in (v for v in views(name) if v.get(ANDROID + "orientation") == "horizontal"):
            for label, value in zip(row, list(row)[1:]):
                if label.tag == value.tag == "TextView" and label.get(ANDROID + "layout_width") == "0dp":
                    assert label.get(ANDROID + "layout_marginEnd") == "16dp", (name, label.get(ANDROID + "text"))
    sources = [SETTINGS, UPDATE, APP / "app" / "src" / "assistant" / "kotlin" / "sdv" / "cockpit" / "AssistantActivity.kt"]
    for p in sources:
        assert "const val TEXT_SP = 24f" in code(p), p.name
        assert set(re.findall(r"(?:textSize = |setTextSize\()([^\n]*)", code(p))) <= {"TEXT_SP"}, p.name


def test_the_reader_does_not_wait_for_car_service_on_the_main_thread():
    reader = code(READER)
    assert "Car.createCar(context, handler, Car.CAR_WAIT_TIMEOUT_DO_NOT_WAIT)" in reader
    assert "WAIT_FOREVER" not in reader and reader.count("createCar(") == 1


def test_the_model_imports_nothing_from_android():
    for p in (MODEL, VHAL_IDS, LIVE_MODEL, BRIDGE_MODEL):
        imports = re.findall(r"^import (\S+)", text(p), re.M)
        assert not [i for i in imports if i.split(".")[0] in ("android", "androidx")], p
        assert not re.search(r"\bandroidx?\.", code(p)), p


# --- the build contract ----------------------------------------------------------------------------------------------

def test_the_root_build_declares_the_two_plugins_at_their_versions_and_nothing_else():
    assert text(APP / "build.gradle.kts") == BUILD_FILES["build.gradle.kts"]


def test_the_app_build_has_one_test_dependency_and_no_signing_or_androidx():
    build = text(APP / "app" / "build.gradle.kts")
    for word in ("signingConfig", "storeFile", "androidx", "compose", "isMinifyEnabled = true"):
        assert word not in build, word
    assert build == BUILD_FILES["app/build.gradle.kts"]


def test_the_settings_and_properties_fetch_nothing_else():
    assert text(APP / "settings.gradle.kts") == BUILD_FILES["settings.gradle.kts"]
    props = text(APP / "gradle.properties")
    assert "dependency.verification" not in props
    assert props == BUILD_FILES["gradle.properties"]


def test_the_wrapper_pins_its_distribution_and_verification_is_on():
    props = text(APP / "gradle" / "wrapper" / "gradle-wrapper.properties").split("\n")
    assert "distributionSha256Sum=a74b0d619ee5e00f660528209c00d653b176ff2bdd98f449573c5817c74cb8ff" in props
    assert "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.14.9-bin.zip" in props
    meta = text(APP / "gradle" / "verification-metadata.xml")
    assert "<verify-metadata>true</verify-metadata>" in meta
    for word in ("<trusted-artifacts", "<trusted-keys", "<ignored-keys"):
        assert word not in meta, word
    for rel, want in WRAPPER_SHA256.items():
        assert hashlib.sha256((APP / rel).read_bytes()).hexdigest() == want, rel


# --- the tree --------------------------------------------------------------------------------------------------------

KEY_NAMES = re.compile(r"\.(jks|keystore|p12|pfx|pk8|pem|key|der|bks)$|keystore", re.I)
KEY_MAGIC = (b"\xfe\xed\xfe\xed", b"\xce\xce\xce\xce", b"\x30\x82")      # JKS, JCEKS, DER (PKCS#8, PKCS#12, X.509)


def test_no_keystore_or_key_by_name_or_first_bytes():
    files = tree_files()
    assert files
    for p in files:
        assert not KEY_NAMES.search(p.name), p
        head = p.read_bytes()
        assert not head.startswith(KEY_MAGIC), p
        assert b"-----BEGIN" not in head, p


def test_text_files_are_ascii_with_lf_and_the_wrapper_files_as_gradle_wrote_them():
    for p in tree_files():
        rel = p.relative_to(APP).as_posix()
        data = p.read_bytes()
        if rel == "gradle/wrapper/gradle-wrapper.jar":
            continue
        if rel == "gradlew":                    # Gradle's script: UTF-8, LF
            data.decode("utf-8")
            assert b"\r" not in data, rel
            continue
        assert all(b < 0x80 for b in data), rel
        if rel in ("gradlew.bat", "gradle/verification-metadata.xml"):  # written by Gradle on Windows: CRLF allowed
            assert b"\r" not in data.replace(b"\r\n", b""), rel
            continue
        assert b"\r" not in data, rel


def test_the_tree_holds_the_wrapper_files_and_no_python():
    rels = {p.relative_to(APP).as_posix() for p in tree_files()}
    assert set(WRAPPER) <= rels
    assert not [r for r in rels if r.endswith(".py")]
    assert KT_TEST.is_dir() and list(KT_TEST.glob("*.kt"))


def test_the_tree_is_exactly_the_packages_files():
    """A new source set's manifest, a Java file or a key under an IDE directory is a file this list does not hold."""
    assert {p.relative_to(APP).as_posix() for p in tree_files()} == FILES


def test_the_ignore_and_attribute_files():
    ignore = text(APP / ".gitignore").split("\n")
    for pat in ("build/", ".gradle/", ".kotlin/", "local.properties", "*.apk", "*.aab", "*.jks", "*.keystore",
                "*.p12", "*.pk8", "*.x509.pem"):
        assert pat in ignore, pat
    attrs = text(APP / ".gitattributes").split("\n")
    for line in ("*.jar binary", "gradlew eol=lf", "gradlew.bat eol=crlf", "gradle/verification-metadata.xml -text"):
        assert line in attrs, line


# --- the README ------------------------------------------------------------------------------------------------------

def test_the_readme_holds_the_apps_section_before_the_agents_and_its_row_after_orin_adb():
    """The section stands between the units service's and the cockpit agent's: test_sdv_cockpit.py holds the agent's
    section as the last before the closing heading."""
    readme = text(AAOS / "README.md")
    heads = re.findall(r"^## (.+)$", readme, re.M)
    assert heads[-4:] == ["The units service (Pi 5)", "The cockpit app", "The cockpit agent (Orin)",
                          "What this does not demonstrate"]
    rows = [ln for ln in readme.split("\n") if ln.startswith("| `")]
    names = [re.match(r"\| `([^`]+)`", r).group(1) for r in rows]   # type: ignore[union-attr]
    assert names[names.index("orin-adb") + 1] == "cockpit-app/"
    section = readme.split("## The cockpit app\n", 1)[1].split("## The cockpit agent (Orin)", 1)[0]
    assert "does not demonstrate" in section or "does not show" in section
    assert section.strip().split("\n\n")[-1].startswith("This section does not demonstrate")
    flat = " ".join(section.split())
    assert "are expected to be system permissions (not read on the Pi 5's image)" in flat
    assert "are system permissions" not in flat
    last = " ".join(section.strip().split("\n\n")[-1].split())
    assert ("It does not show that CarService's `CarPropertyManager` serves `0x11400604` to an app from the VHAL's "
            "`0x11400605` on the Pi 5's AOSP 17 (read on the emulator only): if it does not, the speed "
            "unit shows NO DATA") in last
    assert "the app reads it by the SDK's `0x11400604`" in flat
    assert "which CarService is expected to serve from the VHAL's `0x11400605`" in flat
    assert "The app's entry keeps the table's key, `0x11400605`." in flat
    assert "serves `0x11400605` to an app" not in flat and "the app reads the table's `0x11400605`" not in flat
    # the refusal in the tenseless form, not as a run's outcome; the pytest paragraph names MANAGER_ID
    assert "`0x11400605` is refused by `CarPropertyManager`." in flat
    assert "`CarPropertyManager` refused" not in flat
    assert "cockpit entry (the speed units' id through the test's `MANAGER_ID`)" in flat
    # the reader's rule and the NO DATA rule, as sentences
    assert "subscribes through CarService's `CarPropertyManager` and never writes a property" in flat
    assert "shows NO DATA, never a default" in flat
    # what is written, what never is, and what the screen shows
    for words in ("writes only the cockpit table's settable entries", "`VEHICLE_SPEED_DISPLAY_UNITS` stays report only",
                  "the row-2 set points: neither has a row", "never rounded onto it", "A write is made only on a tap",
                  "never the one asked for", "rows R1-R6 and every property in `NOT_WRITTEN` are refused",
                  "not marked distraction optimised", "as a local change"):
        assert words in flat, words
    for words in ("No write has been made on the emulator or the Pi 5", "`CAR_VENDOR_EXTENSION`",
                  "the no-setup restriction",
                  "It does not show that a setting written before the units service's restore ends is kept"):
        assert words in last, words
    assert "writes nothing" not in flat and "takes no input" not in flat
    # the config calls' limit beside the claim, and the NOT IN TABLE rule as the model has it (NO DATA first)
    for words in ("are held only by compiling them against the SDK's `android.car.jar`",
                  "are from memory of the platform and not read on an image",
                  "a config the VHAL changes later is not followed",
                  "a set point that was read shows NOT IN TABLE (NO DATA while it is not read)",
                  "the app never falls back to `TEMP_GRID`"):
        assert words in flat, words
    assert "With no grid of that form a set point shows NOT IN TABLE" not in flat


# --- the reader's stop, the marker and the resources ----------------------------------------------------------------

def test_the_reader_forgets_its_readings_on_stop_and_ignores_posts_after_it():
    """NO DATA on the device side: stop() empties the map and tells the screen; a reading posted before stop() and
    run after it is dropped, as its manager is null."""
    src = code(READER)
    stop = src.split("fun stop()", 1)[1].split("private fun", 1)[0]
    assert "        car = null\n        readings.clear()\n        onChange(HashMap(readings))\n" in stop
    # the guard below drops a late reading only because stop() and lost() clear the manager
    assert "        manager?.unsubscribePropertyEvents(callback)\n        manager = null\n" in stop
    assert stop.index("        manager = null\n") < stop.index("        car = null\n")
    lost = src.split("    private fun lost() {\n", 1)[1]
    assert lost.startswith("        manager = null\n")
    assert "handler.post { if (manager != null) take(value) }" in src
    assert "handler.post { if (manager != null) put(PropKey(propId, areaId), Reading.Unavailable) }" in src


def test_the_app_never_names_the_vendor_property_of_the_restore():
    """An app may not read the vendor property: what it reads is the global setting of RestoreModel."""
    for p in tree_files():
        if p.suffix in (".kt", ".xml") and p.name != "verification-metadata.xml":
            assert not re.search(r"vendor\.sdv|SystemProperties|getprop", text(p)), p


def test_the_resources_hold_labels_only():
    for name in ("activity_main.xml", "activity_settings.xml", "activity_links.xml", "activity_update.xml"):
        layout = text(RES / "layout" / name)
        texts = re.findall(r'android:text="([^"]*)"', layout)
        assert texts and all(t.startswith("@string/") for t in texts), name
    strings = ET.parse(str(RES / "values" / "strings.xml")).getroot()
    for s in strings.iter("string"):
        if s.get("name") in ("temperature_row1_left", "temperature_row1_right"):
            assert re.sub(r"Row 1", "", s.text or "") and not re.search(r"\d", re.sub(r"Row 1", "", s.text or ""))
        else:
            assert not re.search(r"\d", s.text or ""), s.get("name")


def test_the_settings_screen_drops_a_tap_made_through_another_window():
    """On the root view, whose dispatch every row's button goes through."""
    for name in ("activity_settings.xml", "activity_update.xml"):
        root = ET.parse(str(RES / "layout" / name)).getroot()
        assert root.get(ANDROID + "filterTouchesWhenObscured") == "true"
        assert text(RES / "layout" / name).count("filterTouchesWhenObscured") == 1


def test_an_update_is_answered_only_on_a_tap_and_only_for_the_offer_on_the_screen():
    page = code(UPDATE)
    assert page.count("answer(Answer.") == 2 and page.count("setOnClickListener") == 3
    assert "yes.setOnClickListener { answer(Answer.YES) }" in page and "no.setOnClickListener { answer(Answer.NO) }" in page
    body = page.split("private fun answer(a: Answer) {", 1)[1].split("\n    }\n", 1)[0]
    assert "val u = update ?: return" in body and "UpdateStore.load(this)?.offer != u.offer" in body and "!UpdateModel.asks(u, " in body
    # seen is said only by a page that is in front; and nobody else keeps an answer
    look = page.split("private fun look() {", 1)[1].split("\n    }\n", 1)[0]
    assert "if (u == null || !resumed || body.isLayoutRequested) return" in look and page.count("UpdateStore.keep(") == 2
    assert "if (after != said) UpdateStore.keep(this, u, after)" in look and page.count("look()") == 3
    assert "-> body.post { look() } }" in page            # inside the listener isLayoutRequested still holds, and look() returns
    store = code(KT / "UpdateReceiver.kt")
    assert "UpdateModel.toKeep(lines)" in store and "UpdateModel.kept(prefs(context)" in store and "putString(LINES, lines)" not in store
    # a yes only after the end of the text; another text starts at its top
    assert "if (a == Answer.YES && !UpdateModel.mayInstall(u, readOffer, reader.restricted)) return" in body
    assert "if (end) readOffer = u.offer" in look and page.count("readOffer = ") == 1
    assert "if (UpdateModel.turned(update, u)) scroll.scrollTo(0, 0)" in page.split("private fun show() {", 1)[1]
    assert [p.name for p in sorted(KT.glob("*.kt")) if "UpdateStore.keep(" in code(p)] == ["UpdateActivity.kt"]
    src = code(UPDATE_RECEIVER)
    assert src.index("UpdateStore.save(") < src.rindex("resultCode = StatusChannel.TAKEN")
    assert "if (intent.action != UpdateChannel.ACTION) return" in src and src.count("Extra") == 2


def test_only_the_links_page_names_the_orin_to_the_driver():
    strings = {s.get("name"): s.text or "" for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert [k for k, v in strings.items() if "Orin" in v] == ["link_orin"]
    for k in ("update_unknown", "update_unknown_never"):
        assert "no word from the vehicle\\'s computer" in strings[k]


def test_the_main_screens_line_of_an_update_is_not_behind_the_lock_and_a_locked_button_is_grey():
    act = code(ACTIVITY)
    assert "UpdateModel.notice(it, s.orin)" in act and act.count("updateNotice.visibility = ") == 1
    for lock in ("reader.onRestricted = {", "reader.onLocked = {"):
        assert "updateNotice" not in act.split(lock, 1)[1].split("\n        }\n", 1)[0]
    assert act.count("openUpdate.setTextColor(getColorStateList(") == 1
    for name in ("update_button", "update_button_open"):
        first, last = ET.parse(str(RES / "color" / (name + ".xml"))).getroot()
        assert first.get(ANDROID + "state_enabled") == "false" and last.get(ANDROID + "state_enabled") is None
    row = {v.get(ANDROID + "id"): v for v in views("activity_main.xml")}
    for b in ("open_links", "open_settings", "open_update"):
        assert row["@+id/" + b].get(ANDROID + "paddingHorizontal") == "4dp" and row["@+id/" + b].get(ANDROID + "maxLines") == "1"
    scroll = next(v for v in views("activity_update.xml") if v.tag == "ScrollView")
    assert scroll.get(ANDROID + "fadeScrollbars") == "false"


def test_each_refusal_has_its_own_text_on_the_settings_screen():
    """Refusal's members and the screen's exhaustive `when` name the same set, each to its own string."""
    model = code(WRITE_MODEL)
    enum = re.search(r"enum class Refusal \{\n(.*?)\n\}", model, re.S)
    assert enum
    members = re.findall(r"^    ([A-Z_]+),$", enum.group(1), re.M)
    assert members and len(members) == len(set(members))
    texts = re.findall(r"^        Refusal\.([A-Z_]+) -> R\.string\.(\w+)$", code(SETTINGS), re.M)
    assert [m for m, _s in texts] == members
    assert len({s for _m, s in texts}) == len(members)
    strings = {s.get("name") for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert {s for _m, s in texts} <= strings
    by_name = {s.get("name"): (s.text or "").strip()
               for s in ET.parse(str(RES / "values" / "strings.xml")).getroot().iter("string")}
    assert all(by_name[s] for _m, s in texts)    # no refusal text is blank
    shown = [by_name[s] for _m, s in texts]
    assert len(set(shown)) == len(shown), shown    # each refusal reads differently, not only by its string's name
