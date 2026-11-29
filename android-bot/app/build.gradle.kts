plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

android {
    namespace = "com.millionx.bot"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.millionx.bot"
        minSdk = 30
        targetSdk = 35
        versionCode = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()
        versionName = "0.2.0"
        // arm64-v8a = real phones (S25 Ultra). Override with -PmxAbis=arm64-v8a,x86_64 for an emulator.
        val abis = (project.findProperty("mxAbis") as String? ?: "arm64-v8a").split(",").map { it.trim() }
        ndk { abiFilters += abis }
    }

    // The signing key never lives in git. CI decodes it from GitHub secrets into a temp file
    // (MXBOT_KEYSTORE_FILE, MXBOT_KEYSTORE_PASSWORD, MXBOT_KEY_ALIAS, MXBOT_KEY_PASSWORD).
    signingConfigs {
        create("owner") {
            val ks = System.getenv("MXBOT_KEYSTORE_FILE")
            if (ks != null && file(ks).exists()) {
                storeFile = file(ks)
                storePassword = System.getenv("MXBOT_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("MXBOT_KEY_ALIAS")
                keyPassword = System.getenv("MXBOT_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            val owner = signingConfigs.getByName("owner")
            signingConfig = if (owner.storeFile != null) owner else null
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { compose = true }
    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

// The bot's Python package (../../bot/src/mxbot) runs inside the app. Package versions are
// the Chaquopy builds for Python 3.12 (same list as bot/requirements-android.txt, which CI
// uses to run the whole test-suite before building the APK).
chaquopy {
    defaultConfig {
        version = "3.12"
        pip {
            install("httpx>=0.27,<0.30")
            install("websockets>=13,<18")
            install("pydantic==1.10.27")
            install("tzdata")
            install("numpy==1.26.2")
            install("pandas==2.1.3")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir("../../bot/src")
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
}
