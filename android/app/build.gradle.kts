import java.util.Base64
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

fun readDesktopVersion(): Pair<String, Int> {
    val fallbackVersion = "1.0.1"
    val fallbackCode = 10001
    val metaFile = rootProject.file("../launcher/release_metadata.py")
    if (!metaFile.isFile) return fallbackVersion to fallbackCode
    val text = metaFile.readText(Charsets.UTF_8)
    val product = Regex("""PRODUCT_VERSION\s*=\s*["']([^"']+)["']""")
        .find(text)?.groupValues?.getOrNull(1)?.trim() ?: fallbackVersion
    val qualifier = Regex("""VERSION_QUALIFIER\s*=\s*["']([^"']*)["']""")
        .find(text)?.groupValues?.getOrNull(1)?.trim() ?: ""
    val parts = product.split(".")
    val code = if (parts.size >= 3) {
        val major = parts[0].toIntOrNull() ?: 0
        val minor = parts[1].toIntOrNull() ?: 0
        val patch = parts[2].toIntOrNull() ?: 0
        major * 10000 + minor * 100 + patch
    } else {
        fallbackCode
    }
    return (product + qualifier) to code
}

val (appVersionName, appVersionCode) = readDesktopVersion()

android {
    namespace = "com.nathanneurotic.ps2servers"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.nathanneurotic.ps2servers"
        minSdk = 21
        targetSdk = 35
        versionCode = appVersionCode
        versionName = appVersionName

        externalNativeBuild {
            cmake {
                // 16 KB pages: required by newer phones, harmless on older ones.
                arguments += "-DANDROID_SUPPORT_FLEXIBLE_PAGE_SIZES=ON"
            }
        }
    }

    // CHD decoding: libchdr, the same decoder and pin the desktop uses.
    ndkVersion = "27.2.12479018"
    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    val keystoreB64 = System.getenv("ANDROID_KEYSTORE_BASE64")?.trim().orEmpty()
    val keystorePathEnv = System.getenv("ANDROID_KEYSTORE_PATH")?.trim().orEmpty()
    val storePasswordEnv = System.getenv("ANDROID_KEYSTORE_PASSWORD")
    val keyAliasEnv = System.getenv("ANDROID_KEY_ALIAS")
    val keyPasswordEnv = System.getenv("ANDROID_KEY_PASSWORD")
    val requireReleaseSigning = System.getenv("ANDROID_REQUIRE_RELEASE_SIGNING")
        ?.trim()?.lowercase() in setOf("1", "true", "yes")
    val decodedKeystoreFile = layout.buildDirectory.file("signing/release.keystore")
    val hasReleaseCredentials = (keystoreB64.isNotEmpty() || (keystorePathEnv.isNotEmpty() && file(keystorePathEnv).isFile)) &&
        !storePasswordEnv.isNullOrEmpty() &&
        !keyAliasEnv.isNullOrEmpty() &&
        !keyPasswordEnv.isNullOrEmpty()

    val prepareReleaseKeystore by tasks.registering {
        val outProvider = decodedKeystoreFile
        val b64 = keystoreB64
        mustRunAfter(tasks.matching { it.name == "clean" })
        onlyIf { b64.isNotEmpty() }
        outputs.file(outProvider)
        outputs.upToDateWhen { false }
        doLast {
            val outFile = outProvider.get().asFile
            outFile.parentFile.mkdirs()
            outFile.writeBytes(Base64.getDecoder().decode(b64))
        }
    }

    signingConfigs {
        getByName("debug") {
            enableV1Signing = true
            enableV2Signing = true
        }
        val resolvedStore = when {
            keystoreB64.isNotEmpty() -> decodedKeystoreFile.get().asFile
            keystorePathEnv.isNotEmpty() -> file(keystorePathEnv)
            else -> null
        }
        if (resolvedStore != null &&
            !storePasswordEnv.isNullOrEmpty() &&
            !keyAliasEnv.isNullOrEmpty() &&
            !keyPasswordEnv.isNullOrEmpty()
        ) {
            create("release") {
                storeFile = resolvedStore
                storePassword = storePasswordEnv
                keyAlias = keyAliasEnv
                keyPassword = keyPasswordEnv
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    tasks.matching { it.name == "validateSigningRelease" || it.name == "packageRelease" }.configureEach {
        dependsOn(prepareReleaseKeystore)
        doFirst {
            if (requireReleaseSigning && !hasReleaseCredentials) {
                throw GradleException(
                    "ANDROID_REQUIRE_RELEASE_SIGNING is enabled, but ANDROID_KEYSTORE_* credentials are incomplete."
                )
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_1_8
        targetCompatibility = JavaVersion.VERSION_1_8
    }

    kotlinOptions {
        jvmTarget = "1.8"
    }

    // The achievement engine is a program, not a library: it has to be
    // unpacked into the app's native library folder to be started.
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    lint {
        abortOnError = true
    }

    // The CHD decode tests and the achievement engine tests use copies of the
    // native code built for this machine; without these they are skipped.
    testOptions {
        unitTests.all { test ->
            System.getenv("PS2SERVERS_CHD_HOST_LIB")?.takeIf { it.isNotBlank() }?.let {
                test.systemProperty("ps2servers.chd.lib", it)
            }
            System.getenv("PS2SERVERS_RA_HOST_ENGINE")?.takeIf { it.isNotBlank() }?.let {
                test.systemProperty("ps2servers.ra.engine", it)
            }
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("com.google.android.material:material:1.11.0")
    implementation("androidx.documentfile:documentfile:1.0.1")
    implementation("androidx.activity:activity-ktx:1.8.2")

    testImplementation("junit:junit:4.13.2")
}
