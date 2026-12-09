plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.earcraft.listening"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.earcraft.listening"
        minSdk = 26
        targetSdk = 34
        versionCode = 1000000
        versionName = "1.0.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    // openFd provides the exact asset size and seekable input for byte ranges.
    androidResources {
        noCompress += listOf("html", "css", "js", "json", "svg", "webmanifest",
            "wav", "flac", "mp3", "m4a", "ogg", "webm", "mp4")
    }
}

dependencies {
    implementation("androidx.activity:activity:1.9.3")
}
