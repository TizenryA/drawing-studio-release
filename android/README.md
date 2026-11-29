# Drawing Studio · Android APK 客户端（v1.0.45）

本目录包含 **Drawing Studio Android 原生壳客户端** 源码与容器化编译配置（`com.tizenry.drawingstudio`）。

## 特性
- **零侵入适配**：同时兼容手机本地 Termux 后端（默认 `http://127.0.0.1:8790`）、局域网 NAS / Docker 与公网 HTTPS 域名。
- **内置服务器切换器**：首次打开支持快速填入本机 Termux、历史服务器列表、`/api/health` 一键连通测速；在 Web 设置页与登录页均提供「切换服务器地址」入口。
- **原生图库与批量 ZIP 下载**：通过 `window.DrawingStudioAndroid` Bridge + 分片传输直接写入手机系统 `下载/DrawingStudio/`（`MediaStore.Downloads`），支持大图、高清视频与批量 ZIP 打包不截断。
- **Google OAuth 外置浏览器**：识别 `accounts.google.com` 等外部域名自动跳转系统浏览器授权，规避 WebView `disallowed_useragent` 限制。
- **多图上传**：支持从手机相册多选参考图与视频直接上传到工作台。

## 使用 Docker 一键构建与签名 Release APK

无需在本机安装 JDK 或 Android Studio：

```bash
# 1. 构建编译环境镜像
docker build -f android/Dockerfile.build -t drawing-studio-android-builder:34 android

# 2. 准备签名密钥（放在项目目录外部，切勿提交到 Git）
mkdir -p ~/.drawing-android-keystore
keytool -genkeypair -v -keystore ~/.drawing-android-keystore/release.jks \
  -alias drawingstudio -keyalg RSA -keysize 2048 -validity 10000

# 3. 编译 Release APK
docker run --rm \
  -v "$(pwd)/android":/workspace \
  -v ~/.drawing-android-keystore:/keystore:ro \
  -e RELEASE_STORE_FILE=/keystore/release.jks \
  -e RELEASE_STORE_PASSWORD="你的密码" \
  -e RELEASE_KEY_ALIAS=drawingstudio \
  -e RELEASE_KEY_PASSWORD="你的密码" \
  drawing-studio-android-builder:34 \
  gradle --no-daemon assembleRelease
```

输出产物位于 `android/app/build/outputs/apk/release/app-release.apk`。
