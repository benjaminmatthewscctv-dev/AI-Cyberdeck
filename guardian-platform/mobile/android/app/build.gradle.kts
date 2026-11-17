import java.util.Properties

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Release signing key (both apps share it: LinkShareActivity, RouteActivity and MoneyStatusProvider are signature
// permissions, so the two apps only trust each other while they are signed alike). The key and its passwords live
// outside the repo: key.properties (storeFile, storePassword, keyAlias, keyPassword) at -PreleaseKeyProperties=<path>,
// else env RELEASE_KEY_PROPERTIES, else %LOCALAPPDATA%\guardian-sentinel\release. Read here, outside android { },
// where `java` would mean Gradle's java extension. Without it a release build falls back to the debug key, and
// build.ps1 -Publish refuses to publish that.
val keyFile: File? = listOfNotNull(
    project.findProperty("releaseKeyProperties")?.toString(),
    System.getenv("RELEASE_KEY_PROPERTIES"),
    System.getenv("LOCALAPPDATA")?.let { "$it/guardian-sentinel/release/key.properties" },
).map { file(it) }.firstOrNull { it.isFile }
val keyProps = Properties().apply { keyFile?.inputStream()?.use { load(it) } }

android {
    namespace = "com.guardian.securitycenter"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.guardian.securitycenter"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = 29                       // CallScreeningService role (Android 10+)
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        // [TESTING-PHASE] cleartext HTTP to LAN / Tailscale nodes. build.ps1 passes TESTING_PHASE=true while
        // testing and false for -Production; the shipped default here must be "false" (tools/testing_phase.py --check).
        // The manifest's networkSecurityConfig: testing allows cleartext; production allows it only for the tunnel
        // address 10.66.66.1 and loopback (res/xml/network_security_production.xml).
        val testingPhase = (project.findProperty("TESTING_PHASE") ?: "false").toString().toBoolean()
        manifestPlaceholders["networkSecurityConfig"] =
            if (testingPhase) "@xml/network_security_testing" else "@xml/network_security_production"
    }

    // Build 17: two apps from one codebase. "security" is Security Center (the same applicationId as every earlier
    // build, so phones update in place); "money" is Guardian Money (purchases, approvals, budget, cards, assistants).
    // build.ps1 builds each with `flutter build apk --flavor <app> -t lib/main.dart | lib/main_money.dart`.
    // Each flavor's own manifest (src/<flavor>/AndroidManifest.xml) and app name (src/<flavor>/res/values) are merged
    // over src/main; the money flavor strips the phone protections it does not run.
    flavorDimensions += "app"
    productFlavors {
        create("security") {
            dimension = "app"
            applicationId = "com.guardian.securitycenter"
        }
        create("money") {
            dimension = "app"
            applicationId = "com.guardian.money"
        }
    }

    // Release signing key: read at the top of this file (keyFile, keyProps).
    signingConfigs {
        if (keyFile != null) {
            create("release") {
                storeFile = file(keyProps.getProperty("storeFile"))
                storePassword = keyProps.getProperty("storePassword")
                keyAlias = keyProps.getProperty("keyAlias")
                keyPassword = keyProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
            // R8 keep rules: WorkManager's database class is created by reflection, the WireGuard library binds JNI by name (see proguard-rules.pro)
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

dependencies {
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")   // CallerBridge / ScreeningService
    implementation("androidx.core:core-ktx:1.13.1")                              // FileProvider for self-update
    implementation("androidx.work:work-runtime-ktx:2.10.0")                      // Guardian 2: PurchaseWatch, the 15-minute pending-purchase check
    // Part 8: "is it really you?" - BiometricPrompt with a CryptoObject over the Keystore presence key (PresenceKey.kt).
    // local_auth already brings this version in; it is named here because the app's own Kotlin uses it directly.
    implementation("androidx.biometric:biometric:1.1.0")
    // Part 6: Home protection when away — the official WireGuard tunnel library (GoBackend / wireguard-go, Apache-2.0).
    // R8 keep rules for it are in proguard-rules.pro (its native code binds to GoBackend by name).
    implementation("com.wireguard.android:tunnel:1.0.20260102")
    // JVM unit tests (src/test): TunnelRoutesTest checks the "Keep local devices direct" AllowedIPs math
    testImplementation("junit:junit:4.13.2")
}
