# Drawing Studio · Android Termux 部署与搭配 APK 使用指南（v1.0.45）

在 Android 手机/平板上，**Termux** 可以直接以原生 Linux 进程方式运行 Drawing Studio 的 FastAPI 后端（与桌面 Linux / macOS 完全一致的源码与工作流引擎），再由手机浏览器（PWA 添加到桌面）或配套的 **Drawing Studio Android APK** 访问 `http://127.0.0.1:8790` 使用！

> 所有 AI 推理都在你的 Google Colab GPU 上完成，手机只负责轻量控制界面、参数提交、队列与图库管理，占用极小（几十 MB 内存），不耗费手机算力。

---

## 一、准备 Termux（重要：不要用 Google Play 旧版）

1. **安装 Termux**：前往 [F-Droid](https://fdroid.org/packages/com.termux/) 或 [Termux GitHub Releases](https://github.com/termux/termux-app/releases) 下载最新 `universal` / `arm64-v8a` APK 安装。  
   *(Google Play 商店上的旧版 Termux 已停止更新，软件源失效且会安装失败。)*
2. （可选）安装 **Termux:Widget**（同在 F-Droid 下载）：可在手机桌面创建一键启动图标，点一下直接启动后端并打开界面。

---

## 二、一键安装

打开 Termux 后执行（以预编译包为例）：

```bash
pkg update -y && pkg install -y unzip curl
# 将下载到手机 Download 目录的 Termux 版压缩包解压到主目录
termux-setup-storage   # 首次需授权访问手机下载目录
mkdir -p ~/drawing-studio
unzip -o ~/storage/downloads/drawing-studio-1.0.45-android-termux.zip -d ~/drawing-studio
cd ~/drawing-studio

# 一键安装系统依赖与 Python 虚拟环境（耗时约 1~3 分钟）
bash ops/install-termux.sh
```

> **提示**：如果你使用源码仓库 `git clone`，需要已构建好的 `web/dist/` 目录（或先安装 `nodejs-lts` 后执行 `cd web && npm ci && npm run build`）。推荐直接下载 Release 中的 `drawing-studio-1.0.45-android-termux.zip`，开箱即含 `web/dist/`。

---

## 三、启动与登录

```bash
cd ~/drawing-studio
bash ops/start-termux.sh
```

常用参数：
- `bash ops/start-termux.sh --show-password`：在终端直接显示管理员密码
- `bash ops/start-termux.sh --lan`：监听 `0.0.0.0:8790`，允许同一 Wi-Fi 下的平板/电脑访问
- `bash ops/start-termux.sh --no-open`：只启动服务，不自动弹浏览器（适合搭配 Android APK 使用）
- `bash ops/start-termux.sh --port 8790`：自定义监听端口

首次启动会自动生成管理员密码并保存到：
```bash
cat ~/drawing-studio/data/admin-password
```

---

## 四、搭配 Android APK 或 PWA 使用（推荐）

### 方案 A：使用配套 Android APK（最顺滑）
1. 安装 Release 中的 `drawing-studio-1.0.45-android.apk`。
2. 在 Termux 中启动服务端后，打开 **Drawing Studio APK**，服务器地址保持默认的 `http://127.0.0.1:8790`（如连接远程 VPS/家里的 NAS/电脑 Docker，也可随时在设置或登录页点击 **切换服务器地址**）。
3. **优点**：支持原生下载图片与 ZIP 到系统相册/下载目录（`Downloads/DrawingStudio/`）、独立服务器切换、Google OAuth 自动跳转系统浏览器授权后无缝回填。

### 方案 B：Chrome / Edge PWA 安装到桌面
1. 在 Chrome 中访问 `http://127.0.0.1:8790`。
2. 点击浏览器右上角菜单 -> **安装应用 / 添加到主屏幕**，即可以全屏独立窗口运行。

---

## 五、手机端授权 Google Colab / Drive 注意事项

- 在 **设置 -> 账号授权** 中发起 Google OAuth 时，APK 会自动调用系统浏览器打开 Google 登录页。
- **推荐流程**：
  - 本地手机访问 `127.0.0.1:8790` 时，授权后若使用本地回环回调（`http://127.0.0.1:8790/api/oauth/.../callback`），确保 Termux 未被系统杀后台即可自动完成。
  - 若使用「手动复制回调 URL / 授权码」模式：授权完成后复制浏览器地址栏中的完整 URL（即便页面提示无法连接，地址栏里也已经带着 `code=...`），切回 App 粘贴并提交即可，零公网要求。
- 支持添加多个 Colab 账号槽位与开启 **自动排队抢卡**（关机/空闲期不影响账号安全切换）。

---

## 六、桌面一键图标（Termux:Widget）与防杀后台建议

1. 执行安装桌面快捷脚本：
   ```bash
   cd ~/drawing-studio
   bash ops/install-termux.sh --install-widget
   ```
   然后长按手机桌面 -> 添加小组件 -> **Termux:Widget**，即可看到 `Drawing-Studio.sh` 一键启动按钮。
2. **后台保活**：
   - `start-termux.sh` 默认会调用 `termux-wake-lock` 申请唤醒锁，退出时自动释放。
   - 在手机系统设置中将 **Termux** 与 **Drawing Studio** 的电池策略设为 **无限制（允许后台活动）**，避免生成队列中途被系统休眠暂停。
   - **Android 12/13/14+ 幽灵进程限制（Phantom Process Killer）**：若系统频繁误杀 Termux 子进程，可在 **开发者选项** 中开启「停用子进程限制（Disable child process restrictions）」。

---

## 七、常见问题与升级

- **`pydantic-core` 编译失败或较慢**：`install-termux.sh` 会优先尝试 `pkg install python-pydantic-core`，如仓库缺失则自动安装 `rust binutils clang` 编译一次并缓存进 `.venv`，请保持网络畅通与约 1GB 空闲空间。
- **数据备份与升级**：所有任务记录、画廊数据库和 OAuth 凭据都在 `~/drawing-studio/data/` 与 `~/drawing-studio/config/private/`。升级新版本时直接覆盖解压代码文件后重新运行 `bash ops/install-termux.sh`，即可保留全部历史配置与密码。
