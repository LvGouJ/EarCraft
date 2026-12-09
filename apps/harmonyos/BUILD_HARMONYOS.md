# HarmonyOS NEXT 真机安装

用 DevEco Studio 5.0 或更新版本打开 `apps/harmonyos`，选择 HarmonyOS 5.0.0（API 12）或更高版本的 SDK。调试安装需要华为账号与支持 HarmonyOS NEXT 的真机。

```mermaid
flowchart LR
    A[生成离线资源] --> B[打开鸿蒙工程]
    B --> C[连接设备并配置调试签名]
    C --> D[Run 安装 HAP]
    D --> E[飞行模式验收]
```

1. 在仓库根目录生成或更新工程里的网页、素材索引和音频。

   ```powershell
   python -B scripts/build_mobile_bundle.py --target harmonyos
   ```

2. 在平板或手机上开启开发者选项和 USB 调试，连接电脑，确认设备上的调试授权。回到 DevEco Studio，确认设备出现在设备选择器里。
3. 在 DevEco Studio 登录华为账号，打开 **File → Project Structure → Project → Signing Configs**，勾选 **Automatically generate signing** 并应用。工具会为当前设备生成调试签名。
4. 选择 `entry` 和已连接的设备，点 **Run**。DevEco Studio 会编译、签名并安装 HAP。构建产物位于 `entry/build/default/outputs/default/`。签名配置就绪后，也可在 DevEco 命令行环境从工程根目录执行：

   ```text
   hvigorw assembleHap --mode module -p product=default -p buildMode=debug --no-daemon
   ```

5. 断开 USB，打开飞行模式并关闭 Wi-Fi，冷启动 EarCraft。页面应显示「离线独立运行」，可加载素材、拖动播放进度并作答。用导入页选择设备上的音频和 SRT/VTT，保存后退出重开，确认音频与成绩仍可读取。最后在看板用「导出学习记录 JSON」将文件保存到设备。

更新语料时，先在桌面素材库准备好数据及媒体文件，停止正在更新素材库的桌面进程，再重复第 1 步并重新构建。资源包包含桌面目录中引用的媒体与题目，打算分享安装包时请使用获准随包分发的素材。安装后的本地训练数据保存在应用中，首次初始化时写入随包素材。卸载或清除应用数据前，可在看板导出成绩 JSON。

- [华为 DevEco Studio 命令行构建说明](https://developer.huawei.com/consumer/en/doc/harmonyos-guides-V5/ide-command-line-building-app-V5/)
- [华为 ArkWeb 文件选择说明](https://developer.huawei.com/consumer/cn/doc/HarmonyOS-Guides/web-file-upload/)
