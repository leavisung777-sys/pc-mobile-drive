# 📁 PC Mobile Drive

一款轻量、移动优先（Mobile-First）的**个人电脑手机网盘**，打开手机浏览器即可访问自己电脑的文件系统、预览与传输文件、远程截屏/剪贴板/锁屏，并可选搭配 **Tailscale 异地 HTTPS 访问**、**云端离线备用页** 与 **AstrBot AI 机器人插件**。

---

## ✨ 核心特性

### 1. 手机端个人网盘（开箱即用，无需服务器）
- **免装 App / PWA 体验**：支持 iOS Safari、Chrome、Edge、Firefox 及 Android 主流浏览器，可添加到手机主屏幕当 App 使用。
- **全盘浏览与文件管理**：按目录浏览、搜索、多选批量操作、新建文件夹、重命名、删除、上传与多浏览器兼容下载。
- **富媒体在线预览**：支持图片双指缩放灯箱、视频/音频播放、PDF、代码高亮、Markdown 渲染与 CSV 表格预览。
- **远程电脑快捷工具**：一键远程截屏、双向同步电脑剪贴板、远程锁屏与定时关机（均受登录鉴权保护）。
- **轻量可定制外观**：默认晶透毛玻璃登录页；将你喜欢的图片命名为 `login_bg.webp` 或 `custom_icon.png` 放入 `pcfileweb/` 即可自定义登录壁纸与桌面图标。

### 2. 内置安全防护
- **PBKDF2-SHA256 密码哈希** + 首次访问引导/设置页改密。
- **真实 IP 限流与暴力破解锁定**：输错密码精确提示剩余次数并触发锁定倒计时。
- **Session Cookie 加固**：`HttpOnly` + `SameSite=Lax` + HTTPS 下自动开启 `Secure`。
- **可随时开关的「仅允许 Tailscale 内网访问」**：开启后自动拦截陌生公共 Wi-Fi 局域网（`192.168.x.x` 等）访问，只放行本机与 `100.64.0.0/10`。

### 3. 可选进阶模块（按需启用）
- **Tailscale 免费异地加密访问**：不用公网 IP、不用开路由器端口，手机在 4G/5G 下安全直连电脑。
- **云端离线备用端（`pcfileweb/cloud_fs_standby.py`）**：配合一台轻量云服务器 + Nginx（见 `deploy/nginx_gateway.conf.example`），电脑关机时手机访问不会白屏，自动无缝切换至云端空间。
- **AstrBot QQ/AI 助手插件（`astrbot_plugin_cloud_pc_assistant/`）**：支持聊天框双向传文件、远程截屏/剪贴板/锁屏、按需语音回复、网页防幻觉总结、轻量化学习卡片与记账等。

---

## 🚀 3 分钟快速上手（纯本地网盘）

### 环境要求
- Windows 10/11（也可在 Linux/macOS 运行核心网盘）
- Python 3.10+

### 安装与启动
```bash
# 1. 克隆仓库
git clone https://github.com/leavisung777-sys/pc-mobile-drive.git
cd pc-mobile-drive

# 2. 安装 Python 依赖
pip install -r requirements.txt

# 3. 启动网盘（Windows 可直接双击 start.bat）
cd pcfileweb
python server.py
```

启动后：
- 本机浏览器打开：`http://127.0.0.1:8090`
- 同一局域网手机打开：`http://<你的电脑局域网IP>:8090`（Windows 若无法从手机连入，可右键以管理员身份运行根目录的 `allow_firewall_8090.bat` 放行 8090 端口）
- **后台静默启动**：Windows 可双击 `start_silent.vbs` 无黑框后台运行。

---

## 🌐 进阶配置（可选）

### A. 用 Tailscale 实现手机 4G/5G 异地访问（强烈推荐）
1. 在电脑和手机分别安装 [Tailscale](https://tailscale.com/) 并登录同一个账号。
2. 手机即可通过 `http://<电脑的Tailscale_IP>:8090` 随时随地加密访问你的电脑。
3. 推荐在网盘 **设置 → 安全** 中开启 **「仅允许本机与 Tailscale 访问」**，彻底杜绝陌生局域网扫描风险。

### B. 搭配轻量云服务器做「电脑关机不白屏」离线备用
1. 在云服务器上部署 `pcfileweb/cloud_fs_standby.py`（参考 `deploy/cloud-fs.service.example`）。
2. 使用 Nginx 做主备反向代理（参考 `deploy/nginx_gateway.conf.example`）：电脑在线走电脑，电脑关机自动切云端备用页。
3. 在云服务器上执行 `tailscale serve --bg 8090` 即可获得自动签发的 HTTPS 专属域名。

### C. 搭配 AstrBot 机器人插件
将 `astrbot_plugin_cloud_pc_assistant/` 目录打包为 `.zip` 后，在 AstrBot WebUI 的插件管理中上传安装，并在插件配置中填写你电脑的 `pc_web_url`（如 `http://100.x.x.x:8090`）、网盘密码与管理员 QQ 号即可。

---

## 📂 目录结构

```text
pc-mobile-drive/
├── pcfileweb/                          # 核心手机网盘前后端
│   ├── server.py                       # FastAPI 主服务
│   ├── index.html                      # 移动优先单页前端
│   ├── config.example.json             # 配置文件模板
│   └── cloud_fs_standby.py             # 可选：云端离线备用服务
├── astrbot_plugin_cloud_pc_assistant/  # 可选：AstrBot 联动插件
├── deploy/                             # 可选：Nginx 主备反代、Systemd 与恢复脚本示例
├── requirements.txt                    # Python 依赖清单
├── start.bat                           # Windows 一键启动脚本
├── start_silent.vbs                    # Windows 无黑框后台启动脚本
├── allow_firewall_8090.bat             # Windows 8090 端口放行脚本
└── LICENSE                             # MIT 开源协议
```

---

## 🔒 安全建议

- **切勿直接把 8090 端口裸露到公网**，推荐仅在局域网或通过 Tailscale / WireGuard 等加密内网访问。
- 首次启动后请立即在设置页配置**强密码**，并确保不要将本地生成的 `config.json`、`sessions.json` 提交到任何公开仓库。

## 📄 License

本项目基于 [MIT License](LICENSE) 开源，欢迎 Star、Fork 和二次定制！
