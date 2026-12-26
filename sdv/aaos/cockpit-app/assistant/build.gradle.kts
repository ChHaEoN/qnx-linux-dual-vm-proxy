plugins {
    id("com.android.library")
    id("org.jetbrains.kotlin.android")
}

// The last release that holds the whole runtime: 0.20 and later need LiteRT artifacts that bring in AndroidX.
val litertlm = "0.19.1"

android {
    namespace = "sdv.cockpit.assistant"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig { minSdk = 35 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

// The host's tests run the same Kotlin API from the runtime's JVM artifact, which holds the host's native library.
configurations.matching { it.name.endsWith("UnitTestRuntimeClasspath") }.configureEach {
    exclude(group = "com.google.ai.edge.litertlm", module = "litertlm-android")
}

dependencies {
    implementation("com.google.ai.edge.litertlm:litertlm-android:$litertlm")
    testImplementation("junit:junit:4.13.2")
    testRuntimeOnly("com.google.ai.edge.litertlm:litertlm-jvm:$litertlm")
}

// The phrase lists, and the model file when the build is given -PassistantModel=PATH: without it the model's test is
// skipped. -PassistantDump=PATH writes the training phrases' vectors for sdv/aaos/assistant/head.py;
// -PassistantSentences=PATH writes PATH.out, what the assistant proposes for each line of that file.
tasks.withType<Test>().configureEach {
    val phrases = rootDir.resolve("../assistant")
    inputs.dir(phrases)
    systemProperty("assistant.phrases", phrases.path)
    for (name in listOf("assistantModel", "assistantDump", "assistantSentences")) {
        providers.gradleProperty(name).orNull?.let { systemProperty(name, it) }
    }
}
