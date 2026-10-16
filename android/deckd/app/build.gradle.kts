import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// The release signing key lives outside the repo; keystore.properties (gitignored) says where. Updates only install over an app
// signed with the same key, so that key and its password must be kept - lose them and the next update needs an uninstall first.
val signing = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.cyberdeck.gaugelink"
    compileSdk = 36

    defaultConfig {
        // DeckD keeps Gauge Link's application id on purpose: it installs over Gauge Link (settings, deck token and the update
        // permission carry over) and every Gauge Link already on a phone offers it as its next update.
        applicationId = "com.cyberdeck.gaugelink"
        minSdk = 26
        targetSdk = 36
        versionCode = 10
        versionName = "2.3"
    }

    signingConfigs {
        create("release") {
            if (signing.isNotEmpty()) {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        // A debug build installs NEXT TO the release app instead of over it: its own id (com.cyberdeck.gaugelink.dev), its own
        // settings, "DeckD dev" in the launcher (src/debug/res). It is signed with the debug key, so it never updates the release app.
        debug {
            applicationIdSuffix = ".dev"
            versionNameSuffix = "-dev"
        }
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    implementation("androidx.health.connect:connect-client:1.1.0")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    testImplementation("junit:junit:4.13.2")
    // the real org.json for unit tests: android.jar only has stubs, and GaugeLinkHttp.parseStatus is tested on a PC
    testImplementation("org.json:json:20240303")
}
