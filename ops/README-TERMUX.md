# Drawing Studio · Android Termux 一键运行与使用指南（v1.2.1）

> **想零配置开箱即用？** 请直接下载安装 **`drawing-studio-1.2.1-android.apk`**，它已经自带完整 Python 3.12 + FastAPI 后端与 React 前端（支持离线启动界面、内置 50 个工作流（含 8 个原生共 58 个）、模型直下 Drive 与 LLM Studio），**无需安装 Termux**！  
> 如果你想在 Termux 中使用原生 `ffmpeg`（视频提取首尾帧 / 多段视频拼接）或直接跑命令行脚本，请使用下方 Termux 方案。

---

## 一、最简一键运行（推荐：一行命令搞定）

1. 从 [F-Droid](https://fdroid.org/packages/com.termux/) 或 [Termux GitHub Releases](https://github.com/termux/termux-app/releases) 安装 Termux（切勿使用 Google Play 停止维护的旧版）。
2. 打开 Termux，直接复制执行这一行命令（全自动下载预构建包、免 Rust 秒装依赖并立即启动）：

```bash
curl -fsSL https://raw.githubusercontent.com/TizenryA/drawing-studio-release/main/ops/termux-oneclick.sh | bash
```

*(国内网络如访问 GitHub 较慢，可先下载 GitHub Release 中的 `drawing-studio-1.2.1-android-termux.zip`，看下方「本地压缩包一键启动」；或设置代理前缀：`GITHUB_PROXY=https://ghproxy.net/ curl -fsSL ... | bash`。)*

---

## 二、本地压缩包直接运行（`drawing-studio-1.2.1-android-termux.zip`）

解压后压缩包根目录自带 **`run-termux.sh`** 与 **`TERMUX-使用说明.txt`**（并内置 `ops/deploy_llm.py` 与 `ops/download_models.py` CLI），两条命令即可启动：

```bash
pkg update -y && pkg install -y unzip
termux-setup-storage
mkdir -p ~/drawing-studio
unzip -o ~/storage/downloads/drawing-studio-1.2.1-android-termux.zip -d ~
cd ~/drawing-studio-1.2.1
bash run-termux.sh
```

> 首次运行会自动安装系统依赖（`python-pillow` / `ffmpeg` / 纯 Python FastAPI，无需编译 Rust `pydantic-core`）、创建 `.venv` 虚拟环境、打印管理员初始密码并自动拉起浏览器访问 `http://127.0.0.1:8790`。

---

## 三、常用启动参数

```bash
bash run-termux.sh                  # 默认本机 127.0.0.1:8790 启动并显示初始密码
bash run-termux.sh --lan            # 监听 0.0.0.0:8790，允许同 Wi-Fi 设备访问
bash run-termux.sh --no-open        # 只启动服务不自动弹浏览器（适合搭配 APK 远程模式）
bash run-termux.sh --port 9000      # 自定义端口
```

---

## 四、搭配 PWA / Android APK 与桌面小组件

- **Chrome PWA 安装**：浏览器打开 `http://127.0.0.1:8790` → 右上角菜单 → **添加到主屏幕 / 安装应用**。
- **搭配 Android APK 远程模式**：在 `drawing-studio-1.2.1-android.apk` 的设置或登录页点击 **切换运行模式 / 服务器** → 选择 **远程服务器模式（连接 Termux / Docker / VPS）** → 填入 `http://127.0.0.1:8790`。
- **桌面一键启动图标（Termux:Widget）**：
  ```bash
  bash ops/install-termux.sh --install-widget
  ```
  安装 F-Droid 的 **Termux:Widget** 后，在桌面添加小组件即可一键启动 `Drawing-Studio.sh`。

---

## 五、防杀后台与常见问题

1. 在系统设置中将 **Termux** 电池管理设为 **无限制 / 允许后台高耗电**（脚本已自动申请 `termux-wake-lock`）。
2. **Android 12/13/14+ 幽灵进程杀手（Signal 9）**：在手机「开发者选项」中开启 **停用子进程限制（Disable child process restrictions）**。
3. **升级保留数据**：所有数据位于 `data/`、凭据位于 `config/private/`。重新执行升级解压或 `termux-oneclick.sh` 时会自动保留原有数据库、图库与管理员密码。
