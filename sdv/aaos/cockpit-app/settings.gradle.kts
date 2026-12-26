pluginManagement {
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
