package sdv.cockpit.assistant

import java.text.Normalizer

/**
 * The word check behind the model. A command from the model stands only when every word of the sentence is in that
 * command's own small vocabulary and the words have the form the command needs. One word it does not hold, or one sign
 * such as a minus, a percent or a question mark, refuses the sentence. So a denial, a bound, a comparison or another
 * thing in the car needs no list of its own: its words are in no vocabulary. The check never makes a command and never
 * changes one; a sentence it does not know is a miss. German and English. ASCII only in this file, so umlauts are
 * escaped.
 */
object Evidence {
    private enum class Kind { FILLER, INTO, CHANGE, UNIT, SIDE, TEMPERATURE, WARM, MOVE, NUMBER, DEGREES }

    /** Phrases of one to [LONGEST] words, each with what it stands for. */
    private class Vocabulary(vararg parts: Pair<Kind, String>) {
        private val kinds: Map<String, Kind> =
            parts.flatMap { (kind, list) -> list.split(",").map { it.trim() to kind } }.toMap()

        /** What the words stand for, the longest phrase first; null when one is in no phrase. */
        fun read(words: List<String>): List<Kind>? {
            val out = ArrayList<Kind>()
            var i = 0
            while (i < words.size) {
                val n = (minOf(LONGEST, words.size - i) downTo 1)
                    .firstOrNull { words.subList(i, i + it).joinToString(" ") in kinds } ?: return null
                out += kinds.getValue(words.subList(i, i + n).joinToString(" "))
                i += n
            }
            return out
        }
    }

    private const val LONGEST = 5
    private const val NUMBER = "#"

    private val ALLOWED = Regex("(?:[\\p{L}\\p{N}\\s.,!'/\u00b0]|(?<=\\p{L})-(?=\\p{L}))*")
    private val WORD = Regex("[\\p{L}']+|\\p{N}+(?:[.,]\\p{N}+)*|\u00b0|/")

    private const val POLITE = "please,bitte,thanks,thank you,danke,the,der,die,das,den,dem,me,mir,uns,can you,could you," +
        "would you,i want,i would like,i'd like,i prefer,i'd prefer,i'd rather,i want to have,i would like to have," +
        "i'd like to have,kannst du,k\u00f6nntest du,ich will,ich m\u00f6chte,ich h\u00e4tte gern,ich h\u00e4tte gerne,will ich," +
        "m\u00f6chte ich,h\u00e4tte ich gern,h\u00e4tte ich gerne"

    private const val UNIT_FILLER = "$POLITE,show,display,set,put,use,give,see,i want to see,i would like to see," +
        "i'd like to see,for,unit,units,reading,readout,my,now,from now on,instead,zeig,zeige,zeigen,anzeigen,an,sehen," +
        "stell,stelle,stellen,einstellen,ein,verwende,nutze,nimm,f\u00fcr,einheit,mein,meine,meinen,jetzt,ab jetzt,lieber"
    private const val CHANGE = "change,switch,wechsle,wechseln,\u00e4ndere,\u00e4ndern,umstellen,umschalten,schalte,um"
    private const val INTO = "to,in,as,auf,zu,als"

    private const val TEMPERATURE = "temperature,temperatur"
    private const val PRESSURE = "pressure,tire,tires,tyre,tyres,tire pressure,tyre pressure,gauge,reifen,reifendruck," +
        "luftdruck,reifenluftdruck,reifendruckanzeige,druckeinheit"
    private const val FUEL = "fuel,tank,volume,level,gauge,tankanzeige,tankinhalt,tankvolumen,kraftstoff,kraftstoffmenge," +
        "kraftstoffanzeige,tankf\u00fcllung"
    private const val BATTERY = "battery,ev,energy,capacity,batterie,batteriekapazit\u00e4t,batterieanzeige,batterieeinheit," +
        "akku,akkustand,akkuenergie,energie"
    private const val DISTANCE = "distance,distances,entfernung,entfernungen,entfernungsanzeige,distanz,distanzen,strecke," +
        "strecken"
    private const val CONSUMPTION = "consumption,fuel consumption,fuel economy,verbrauch,kraftstoffverbrauch," +
        "verbrauchsanzeige"
    private const val SPEED = "speed,speedometer,tacho,tachoanzeige,tachoeinheit,geschwindigkeit"

    private const val KM = "km,kilometer,kilometers,kilometre,kilometres,kilometern"
    private const val MILES = "mi,mile,miles,meile,meilen"
    private const val LITRES = "l,liter,liters,litre,litres,litern"
    private const val GALLONS = "gal,gallon,gallons,us gallons,gallone,gallonen,us gallonen"

    private fun unit(topic: String, units: String) = Vocabulary(
        Kind.FILLER to UNIT_FILLER, Kind.FILLER to topic, Kind.CHANGE to CHANGE, Kind.INTO to INTO, Kind.UNIT to units,
    )

    /** Every "A per B" of the words in [a] and [b]. */
    private fun per(a: String, b: String, how: List<String> = listOf("per", "pro")): String =
        a.split(",").flatMap { x -> how.flatMap { h -> b.split(",").map { "$x $h $it" } } }.joinToString(",")

    private val UNITS: Map<Command, Vocabulary> = mapOf(
        Command.TEMP_UNIT_C to unit("$TEMPERATURE,temperatureinheit,temperaturanzeige,gradanzeige",
            "celsius,degrees celsius,grad celsius,\u00b0 c"),
        Command.TEMP_UNIT_F to unit("$TEMPERATURE,temperatureinheit,temperaturanzeige,gradanzeige",
            "fahrenheit,degrees fahrenheit,grad fahrenheit,\u00b0 f"),
        Command.DISTANCE_KM to unit(DISTANCE, KM),
        Command.DISTANCE_MI to unit(DISTANCE, MILES),
        Command.FUEL_L to unit(FUEL, LITRES),
        Command.FUEL_GAL to unit(FUEL, GALLONS),
        Command.TIRE_KPA to unit(PRESSURE, "kpa,kilopascal,kilopascals"),
        Command.TIRE_PSI to unit(PRESSURE, "psi,pounds per square inch,pfund pro quadratzoll"),
        Command.TIRE_BAR to unit(PRESSURE, "bar"),
        Command.EV_WH to unit(BATTERY, "wh,watt hour,watt hours,wattstunden"),
        Command.EV_AH to unit(BATTERY, "ah,amp hours,ampere hours,amperestunden"),
        Command.EV_KWH to unit(BATTERY, "kwh,kilowatt hour,kilowatt hours,kilowattstunden"),
        Command.CONSUMPTION_DIST_VOL to unit(CONSUMPTION, "mpg," + per(KM, LITRES) + "," + per(MILES, GALLONS) + "," +
            per("distance,distanz,strecke", "volume,volumen", listOf("per", "pro", "over"))),
        Command.CONSUMPTION_VOL_DIST to unit(CONSUMPTION,
            per(LITRES, "$NUMBER km,$NUMBER kilometres,$NUMBER kilometers,$NUMBER kilometer", listOf("per", "pro", "auf")) + "," +
                per("volume,volumen", "distance,distanz,strecke", listOf("per", "pro", "over"))),
        Command.SPEED_UNIT to unit(SPEED, "mph,kmh," + per(KM, "h,hour,stunde") + "," + per(MILES, "h,hour,stunde")),
    )

    private const val LEFT = "left,links,linke,linken"
    private const val RIGHT = "right,rechts,rechte,rechten"
    private const val PLACE = "on,side,seite,auf"
    private const val STEP_FILLER = "$POLITE,$PLACE,it,es,make,turn,mach,mache,machen,drehen,stell,stelle,stellen,a bit," +
        "a little,a little bit,slightly,a step,one step,a notch,one notch,etwas,ein bisschen,bisschen,leicht," +
        "einen schritt,eine stufe,ein"
    private const val HEAT = "$TEMPERATURE,heat,heating,warmth,heizung,heizen,w\u00e4rme"

    private fun step(side: String, warm: String, move: String) = Vocabulary(
        Kind.FILLER to STEP_FILLER, Kind.SIDE to side, Kind.TEMPERATURE to HEAT, Kind.WARM to warm, Kind.MOVE to move,
    )

    private const val WARMER = "warmer,hotter,w\u00e4rmer"
    private const val COOLER = "cooler,colder,k\u00fchler,k\u00e4lter"
    private const val UP = "up,raise,increase,higher,more,hoch,h\u00f6her,mehr,erh\u00f6he,erh\u00f6hen,hochdrehen,hochstellen"
    private const val DOWN = "down,lower,decrease,reduce,less,runter,herunter,niedriger,weniger,senke,senken,verringere," +
        "verringern,reduziere,reduzieren,runterdrehen,herunterdrehen,runterstellen"

    private val STEPS: Map<Command, Vocabulary> = mapOf(
        Command.LEFT_UP to step(LEFT, WARMER, UP), Command.LEFT_DOWN to step(LEFT, COOLER, DOWN),
        Command.RIGHT_UP to step(RIGHT, WARMER, UP), Command.RIGHT_DOWN to step(RIGHT, COOLER, DOWN),
    )

    private fun value(side: String) = Vocabulary(
        Kind.FILLER to "$POLITE,$PLACE,zone,set,put,make,change,adjust,give,stell,stelle,stellen,einstellen,ein,setze," +
            "setzen,bringen,\u00e4ndere,\u00e4ndern,mach,mache",
        Kind.INTO to "to,at", Kind.SIDE to side, Kind.TEMPERATURE to TEMPERATURE, Kind.NUMBER to NUMBER,
        Kind.DEGREES to "degrees,degrees celsius,grad,grad celsius,celsius,\u00b0,\u00b0 c",
    )

    private val VALUES: Map<Command, Vocabulary> =
        mapOf(Command.LEFT_SET to value(LEFT), Command.RIGHT_SET to value(RIGHT))

    /** Whether every word of [text] is one [command] knows, in a form that says that command. The digits of a number
     *  are [Numbers]' to judge. */
    fun supports(command: Command, text: String): Boolean {
        val t = Normalizer.normalize(text, Normalizer.Form.NFC).lowercase().replace('\u2019', '\'')
        if (!ALLOWED.matches(t)) return false
        val words = WORD.findAll(t).map { it.value }
            .map { if (it[0].isLetter() || it[0] == '\u00b0') it else if (it == "/") "per" else NUMBER }.toList()
        UNITS[command]?.let { return isUnit(it.read(words) ?: return false) }
        STEPS[command]?.let { return isStep(it.read(words) ?: return false) }
        return isValue(VALUES.getValue(command).read(words) ?: return false)
    }

    /** One unit. "Change miles" does not say to what, so a changing word needs a "to" right before the unit. */
    private fun isUnit(kinds: List<Kind>): Boolean {
        if (kinds.count { it == Kind.UNIT } != 1) return false
        return Kind.CHANGE !in kinds || kinds.getOrNull(kinds.indexOf(Kind.UNIT) - 1) == Kind.INTO
    }

    /** One side, and either one "warmer" word or one "up" word with the temperature named: "left up" may be a window. */
    private fun isStep(kinds: List<Kind>): Boolean {
        val warm = kinds.count { it == Kind.WARM }
        val move = kinds.count { it == Kind.MOVE }
        return kinds.count { it == Kind.SIDE } == 1 && warm + move == 1 && (warm == 1 || Kind.TEMPERATURE in kinds)
    }

    /** One side and one number, called degrees or a temperature. "To" stands right before the number: "to the left 20
     *  degrees" is a direction. */
    private fun isValue(kinds: List<Kind>): Boolean {
        if (kinds.count { it == Kind.SIDE } != 1 || kinds.count { it == Kind.NUMBER } != 1) return false
        val number = kinds.indexOf(Kind.NUMBER)
        val degrees = kinds.indices.filter { kinds[it] == Kind.DEGREES }
        return kinds.indices.all { kinds[it] != Kind.INTO || it == number - 1 } &&
            (if (degrees.isEmpty()) Kind.TEMPERATURE in kinds else degrees == listOf(number + 1))
    }
}
