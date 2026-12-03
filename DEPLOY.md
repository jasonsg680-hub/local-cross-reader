# 部署说明

本项目是**本地阅读器**：Windows（WebView2 C++）＋ Android（WebView）＋ 一套共享 Web 前端。
支持 TXT / EPUB / PDF / MOBI / AZW3、朗读、预合成、同步、繁简转换、标记。

**仓库只含源码**，模型与构建产物不在这里——按本文一键部署即可。

---

## 一、快速开始（只用阅读功能，不要 AI 朗读）

阅读器本身不需要模型。AI 朗读是可选增强，随时可补装。

| 端 | 方式 |
|---|---|
| 开发调试 | 根目录执行 `node server.js`，浏览器打开 `http://127.0.0.1:8765` |
| Windows | **直接双击 `dist/windows/start.bat`**（仓库已自带编译好的 exe 和全部运行环境，无需编译） |
| Android | Android Studio 打开 `android/`，构建 APK（见下文签名说明） |

仓库已自带编译好的 `dist/windows/LocalReader.exe` 与 `runtime_portable/`（Python + 全部依赖），别人 clone 后无需安装或编译即可运行。只有需要修改 C++ 源码时才用 VS2022 跑 `win/一键构建.bat` 重新编译；WebView2 SDK 的 x64 头文件与库已随仓库提供。

构建脚本会把仓库内 `launch_templates/` 的 `start.bat`、`service.vbs` 复制到 `dist/windows/`。启动脚本优先使用自带运行时，不写死作者电脑路径。

---

## 二、部署 AI 语音模型（推荐，一键）

AI 朗读走本地 `sherpa-onnx + Kokoro` 多语言模型，纯 CPU 可跑，不联网、不上传文本。

**零运行环境依赖**：Python 3.13 及全部依赖（`sherpa-onnx` / `numpy` / `soundfile` / `py7zr`）已随项目打包在 `runtime_portable/`，别人电脑上**不需要安装 Python、不需要 pip、不需要 7-Zip、不需要编译**。启动脚本会自动优先使用这个自带运行时。

**Windows 上双击根目录 `部署模型.bat`**，它会自动：

1. 用自带 Python 从 k2-fsa 官方下载 Kokoro 多语言模型（约 350MB）到 `tts/models/kokoro-multi-lang-v1_0/`
2. 校验模型文件完整性，已有则跳过

也可命令行执行（自带 Python）：

```bash
runtime_portable\Python\python.exe deploy_model.py
```

模型来源（官方 release，可信）：
`https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-multi-lang-v1_0.tar.bz2`

也可以用带界面的下载管理器：双击 `模型下载/打开下载管理器.bat`，在网页里一键下载 Kokoro（自动解压），还能随时暂停/继续；GPT-SoVITS 整合包填自己的直链即可，多个任务可分开控制。详情见 [DETAILS.md](DETAILS.md)。

部署完成后直接双击 `dist/windows/start.bat` 即可，无需手动启动语音服务。
若需手动启动：`runtime_portable\Python\pythonw.exe tts\tts_server.py`（使用自带 Python）。

服务默认监听 `8766`（同时给 Windows 端和局域网内的手机用）。Windows 端 exe 也会自动拉起它，无需手动。

### 可选：GPT-SoVITS 高级音色（5 个克隆音色）

项目内置的「大肥鱼 / 曼波 / 云希风 / 巫师财经 / 诗歌剧」音色依赖 **GPT-SoVITS 整合包**（约 18GB，含 GPU 推理权重），体积太大不进仓库。

**在另一台电脑上复刻出与作者完全一样的音色**，按这个顺序：

1. 双击根目录 `部署模型.bat`（自带 Python，无需安装）下载 Kokoro 基础模型。
2. 下载 GPT-SoVITS v5 整合包（ModelScope/HuggingFace 上的官方包，MIT 许可），双击 `模型下载/打开下载管理器.bat`，把它的直链填进第 ③ 个任务下载，自动解压到 `ai-voice/GPT-SoVITS-v5/GPT-SoVITS-v5-20261006/`。
3. 下载**音色资产包**（约 205MB，含 5 个音色参考音频 + 诗歌剧 v4 权重 + 音色清单），填进下载管理器第 ② 个任务的直链，下载后自动解压装配到整合包对应位置。硬件要求：N 卡，显存建议 ≥12GB；诗歌剧音色建议 ≥20GB。
4. 点下载管理器网页顶部的**「一键体检」**：三组检查（基础朗读 / 整合包底座 / 5 个音色）全绿即表示全部就绪。
5. 双击 `dist/windows/启动阅读器.bat`，8766 会自动拉起 9880/9881/9883 推理进程，音色出现在朗读设置里。

启动脚本已支持自动探测 Python（不再写死作者电脑的路径）：优先找 WorkBuddy 内置 Python，其次项目 `runtime/`、整合包 `runtime/`，最后遍历系统 PATH。只要按第 1 步装了 Python，就能正常拉起服务。

**音色资产包从哪来**：这是作者本机实际使用的音色，由作者在自己电脑运行 `模型下载/打包音色资产.py` 生成 `模型下载/音色资产包.zip`，再自行上传到网盘/对象存储获取直链。仓库不含该包（体积大 + 涉及第三方声线，见包内 `许可说明.txt`）。

只用 Kokoro 自然音色的读者**完全不需要**第 2-5 步。

---

## 三、Android 签名说明

仓库**不含签名私钥** `android/reader.keystore`（避免公开仓库泄露签名密钥）。首次构建前自己生成：

```bash
keytool -genkeypair -v -keystore android/reader.keystore -alias reader \
  -keyalg RSA -keysize 2048 -validity 10000 \
  -storepass reader123 -keypass reader123 \
  -dname "CN=LocalReader, OU=Local, O=Local, L=Local, ST=Local, C=CN"
```

`android/app/build.gradle` 里默认密码是 `reader123`、别名 `reader`，与上面命令一致；改密码请同步改 build.gradle。

构建 / 安装到手机：

- `android/一键安装到手机.bat`（USB 或已配对无线设备）
- `android/一键安装到手机_无线.bat`（Android 11+ 纯无线配对）
- 根目录 `一键生成APK并安装.bat`（构建 + 安装一条龙）

---

## 四、目录结构

| 路径 | 说明 |
|---|---|
| `reader/` | Web 核心（前端三端共用） |
| `win/` | Windows C++/WebView2 壳（含 WebView2 x64 SDK） |
| `android/` | Android Kotlin/WebView 壳 |
| `tts/tts_server.py` | 本地 AI 语音服务（8766） |
| `tts/models/` | Kokoro 模型（**部署脚本下载**，不进仓库） |
| `ai-voice/` | GPT-SoVITS 整合包（**自备**，不进仓库） |
| `deploy_model.py` / `部署模型.bat` | 一键部署 AI 语音模型 |
| `dist/` | Windows / Android 构建产物（不进仓库） |
| `更新记录.md` | 按版本倒序的更新摘要 |

---

## 五、已知限制

- AI 朗读为本地合成，首次加载模型需几秒预热。
- GPT-SoVITS 高级音色依赖 N 卡；无 GPU 时建议只用 Kokoro 音色或系统语音。
- 手机端的 AI 朗读通过局域网连 Windows 的 8766 服务，需同一 Wi-Fi；不连电脑时可用安卓系统自带语音（离线）。
