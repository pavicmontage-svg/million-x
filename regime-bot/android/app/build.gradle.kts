plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.millionx.regime"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.millionx.regime"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "1.0.0"
        ndk { abiFilters += listOf("arm64-v8a") }
    }
    buildTypes {
        release { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

// Python bot (regime_bot) se prije builda kopira u src/main/python (vidi workflow).
chaquopy {
    defaultConfig {
        version = "3.12"
        pip { install("certifi") }
    }
}
