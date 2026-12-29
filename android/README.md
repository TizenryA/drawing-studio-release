# Drawing Studio · 全栈独立 Android APK（v1.2.1）

本目录包含 **Drawing Studio 一体化 Android APK** 工程（`com.tizenry.drawingstudio`，基于 **Chaquopy 17.2.0** 内嵌完整 Python 3.12 + FastAPI + Uvicorn + Pillow + SQLite 控制面与 React `web/dist/` 前端及全部 50 个预设工作流（含 8 个原生共 58 个））。

## 安装即用能力
- **内置全栈模式（默认，免 Termux / 免服务器）**：安装 APK 打开即可自动启动前台服务 `StudioServerService` 运行完整 FastAPI 后端（`127.0.0.1:8790`，可选绑定 `0.0.0.0` 共享局域网），登录页提供 **一键填入本机初始密码** 快捷按钮。
- **内置 50 个预设工作流（含 8 个原生共 58 个）**：首次启动自动将预置的 MOSS / Krea2 / Anima / Illustrious / MiniMax H3 / SeedVR2 工作流写入本地私有数据目录，并保留后续用户自定义修改。
- **视频原生封面与抽帧**：通过 Android `MediaMetadataRetriever` 桥接生成视频缩略图与首尾帧提取（无需外置 ffmpeg 即可完成图库归档与视频预览）。
- **远程模式兼容**：可在设置或登录页随时切换到「远程服务器模式」连接 Termux、NAS Docker 或 VPS。
- **原生下载与外置 OAuth**：支持通过 `MediaStore.Downloads` 将高清原图、视频及批量 ZIP 分片保存到系统 `下载/DrawingStudio/`；Google OAuth 自动跳转系统浏览器授权。

## 构建环境与编译命令（Docker 一键编译 Release APK）

```bash
# 1. 先构建最新前端产物并同步嵌入脚本/工作流到 android Staging 目录
cd web && npm ci && npm run build && cd ..
bash android/prepare-embedded-assets.sh

# 2. 构建带 Python 3.12 + Android SDK 34 + Gradle 8.9 的编译镜像
docker build -f android/Dockerfile.build -t drawing-studio-android-builder:34-py312 android

# 3. 使用独立签名密钥编译 Release APK（仅包含 arm64-v8a，真机体积精简）
docker run --rm \
  -v "$(pwd)/android":/workspace \
  -v ~/.drawing-android-keystore:/keystore:ro \
  -e RELEASE_STORE_FILE=/keystore/release.jks \
  -e RELEASE_STORE_PASSWORD="你的密码" \
  -e RELEASE_KEY_ALIAS=drawingstudio \
  -e RELEASE_KEY_PASSWORD="你的密码" \
  drawing-studio-android-builder:34-py312 \
  gradle --no-daemon assembleRelease
```

输出产物：`android/app/build/outputs/apk/release/app-release.apk`。
