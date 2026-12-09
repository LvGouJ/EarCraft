# 安卓 APK 构建与安装

APK 支持 Android 8.0（API 26）及以上，旧设备请使用仍支持该系统的最新版 Android System WebView。安装后可直接在飞行模式训练、导入设备本地音频和字幕，并通过看板导出 JSON 报告。

## GitHub Actions 云端构建

1. 将工程、`data/earcraft.sqlite3` 和语料引用的 `media/` 文件放入同一个 GitHub 仓库。
2. 在 **Actions → Build EarCraft Android APK → Run workflow** 选择分支并启动。推送涉及离线 App 的文件也会触发构建。
3. 构建成功后，在该次运行页面的 **Artifacts** 下载 `EarCraft-1.0.0-android-debug`，解压得到 `app-debug.apk`。传到手机后，用系统文件管理器打开 APK 安装，按手机提示授权该来源。

## 本地 SDK 构建

准备 JDK 17、Gradle 8.7 和 Android SDK Platform 34、Build Tools 34.0.0。用 Android Studio 的 SDK Manager 安装平台和工具，通过 `ANDROID_HOME` 或工程内的 `local.properties` 指定 SDK。首次构建需要下载 Gradle 与 AndroidX 依赖。

从仓库根目录执行：

```powershell
python -B scripts/build_mobile_bundle.py --target android
Set-Location apps/android
gradle --no-daemon assembleDebug
```

APK 位于 `app/build/outputs/apk/debug/app-debug.apk`。也可用 Android Studio 打开 `apps/android`，同步后运行 `app` 模块到连接的设备。

安装后开启飞行模式并关闭 Wi-Fi，确认「离线独立运行」状态、音频拖动进度、横竖屏切换、本地字幕导入和看板 JSON 导出。退出再打开应用，可以检查 IndexedDB 保存的导入和训练记录。更新语料时，重新运行打包脚本并构建 APK。

- [Android Gradle Plugin 8.5 构建环境要求](https://developer.android.com/build/releases/agp-8-5-0-release-notes)
