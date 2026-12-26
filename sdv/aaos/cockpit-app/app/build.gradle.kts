plugins {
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
