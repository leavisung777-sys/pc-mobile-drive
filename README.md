# 📁 PC Mobile Drive —— 手机随时随地拿自己电脑文件的轻量个人网盘

> **项目初衷**：出门在外、上课开会，或者躺在床上时，经常突然要找电脑里的某个文档、PPT、代码或照片。用第三方公有网盘既要提前上传、又经常限速收费，还担心私人文件隐私；用远程桌面在手机小屏上点鼠标又太折腾。
>
> 所以我做了这个项目：**不用把文件交给任何第三方，打开手机浏览器，就像用网盘 App 一样，随时随地直接浏览、预览、下载自己电脑里的文件，也能把手机里的文件秒传回电脑。**

---

## 🎯 你能用它做什么？

- **随时拿电脑文件**：手机浏览器直接打开电脑磁盘与常用目录（桌面、下载、文档等），支持搜索、首页置顶高频单文件、**NEF/RAW 与非 NEF 格式分组**、相册按年月时间轴分组，以及免下载在线预览（图片双指缩放与跟手滑图、**零依赖 Nikon `.NEF` / RAW 预览**、视频/音频、PDF、Word `.docx`、Excel `.xlsx` 多 Sheet 表格、Markdown、CSV、代码高亮、长文档页内找词高亮）。
- **内置私人暗房摄影画廊（`/gallery`）**：专为摄影爱好者打造的独立展馆页面（搭配云端备用端即可 24 小时独立访问），支持原比例无裁剪瀑布流 / 时间轴 / 按格式视图、实时 RGB 暗房直方图与 5 色取色卡、**10 套创意 EXIF 参数水印模板 + 比例画幅（auto / 3:4 / 1:1）+ 批量水印导出**、**电脑修图目录一键增量同步工作台**（可视化文件夹浏览器、自动按子目录分影集、跨影集去重、PS 无参成片自动借用同名原片 EXIF、双通道实时进度）、**修图前后对比滑杆**（直连电脑本地原片免上传对比 + 滑杆拼接/左右并排/上下拼接 3 模式高清对比图导出）、缺失 EXIF 照片 **4 合 1 参数吸管补全**、幻灯片自动展映与个人摄影数据统计舱。
- **极速响应、断点续传与多层缓存**：支持 `localStorage` 首屏秒开 + `ETag / 304` 静默校验、PWA Service Worker 离线壳缓存、大文件 **4MB 分片断点续传**、云端 24MB 缩略图内存 LRU、本地 SSD 缩略图缓存、目录 30 秒秒切缓存、移动端自适应 `480px / 180px` WebP 省流缩略图与双向大图预加载。
- **压缩包免下载浏览 & 笔记轻编辑**：点开 `.zip` 即可在线查看目录、单文件预览/提取或安全解压（防 Zip Slip）；支持在手机上直接新建和编辑 `.md` / `.txt` / 代码文本。
- **手机文件回传与同 Wi-Fi 自动加速**：支持批量上传到电脑指定目录，兼容 iPhone Safari / Chrome / Edge / Firefox 及 Android 主流浏览器；搭配 Tailscale `serve` 时自动探测同 Wi-Fi 局域网直连加速，出门 5G 自动走云端网关。
- **添加到手机主屏幕当 App 用**：支持 PWA，添加到桌面后全屏打开，体验接近原生 App。
- **附带远程小工具**：支持在手机上一键给电脑**截屏**、**双向同步剪贴板**、**远程锁屏**和**定时关机**。
- **隐私安全可控**：
  - 首次启动自动生成 **12 位随机强密码**（PBKDF2-SHA256 哈希存储，不存明文）；
  - 输错密码限流 + 锁定倒计时；
  - 支持一键开启**「仅允许本机与 Tailscale 内网访问」**，连公共 Wi-Fi 也不怕被别人扫到。

---

## 🧭 先选适合你的使用模式（按需进阶，不必一次全配）

| 模式 | 适用场景 | 需要准备什么 | 预计耗时 |
| :--- | :--- | :--- | :--- |
| 🟢 **模式 1：局域网基础版** | 手机和电脑连**同一个 Wi-Fi**（在家/宿舍/办公室） | 1 台电脑 + 1 部手机 | **3 分钟** |
| 🔵 **模式 2：异地 4G/5G 随时访问（推荐）** | 出门在外用流量也能随时拿家里/宿舍电脑的文件 | 在模式 1 基础上，电脑和手机免费装一个 **Tailscale** | **再加 3 分钟** |
| 🟣 **模式 3：全家桶进阶版（可选）** | 希望**电脑关机也不白屏**，或搭配 **QQ/AI 机器人** 聊着天传文件 | 额外需要 1 台轻量云服务器 / AstrBot | 按需选配 |

> 💡 **新手建议**：先花 3 分钟把 **模式 1** 跑起来，看到手机能打开电脑文件后，再花 3 分钟装个 Tailscale 升级到 **模式 2** 即可满足 95% 的日常需求！

---

## 🐣 零基础保姆级部署教程（Windows）

### 第 1 步：安装 Python（已装过可跳过）
1. 打开 Python 官网下载页：https://www.python.org/downloads/ ，点击黄色按钮下载最新 **Python 3.10+** 安装包。
2. 双击安装时，**务必勾选最底部的 `Add python.exe to PATH`**，然后点 `Install Now` 一路下一步即可。

### 第 2 步：把本项目下载到电脑
- **方式 A（不会用 Git 的新手推荐）**：
  1. 在本页面右上角点击绿色的 **`<> Code`** 按钮 → 点击 **`Download ZIP`**。
  2. 把下载好的压缩包解压到你喜欢的目录（例如 `D:\pc-mobile-drive`）。
- **方式 B（会用 Git）**：
  ```bash
  git clone https://github.com/leavisung777-sys/pc-mobile-drive.git
  ```

### 第 3 步：一键安装依赖
1. 打开你解压好的 `pc-mobile-drive` 文件夹。
2. 点击顶部**文件夹路径栏**，输入 `cmd` 然后按回车（会弹出一个黑色命令行窗口）。
3. 复制下面任意一条命令粘贴进去并回车，等待安装完成：
   ```bash
   # 官方源
   pip install -r requirements.txt

   # 如果国内下载慢，直接用清华镜像源（推荐）：
   pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
   ```

### 第 4 步：启动网盘并查看初始密码
1. 回到 `pc-mobile-drive` 文件夹，双击 **`start.bat`** 启动网盘。
2. 看到窗口提示启动成功，并生成了初始密码后：
   - 打开 `pcfileweb/initial_password.txt`，里面就是自动生成的 **12 位初始登录密码**。
3. 先在电脑浏览器打开 **`http://127.0.0.1:8090`**，输入初始密码登录试试。
4. 登录后建议点击右上角 **设置** → 修改成你自己好记的强密码，改完后把 `initial_password.txt` 删掉即可。

### 第 5 步：用手机访问（同一 Wi-Fi）
1. **放行 Windows 防火墙**（只需做一次）：右键点击根目录的 **`allow_firewall_8090.bat`** → 选择 **「以管理员身份运行」**，允许局域网访问 8090 端口。
2. **查看电脑的访问地址**：在电脑上已打开的网盘网页里，点右上角 **设置 / 访问地址**（或者在黑框/cmd 里输入 `ipconfig` 看 `IPv4 地址`，通常是 `192.168.x.x`）。
3. **手机浏览器打开**：确保手机和电脑连着同一个 Wi-Fi，在手机浏览器输入 `http://你的电脑IP:8090`（例如 `http://192.168.1.105:8090`），输入密码即可浏览电脑全盘！
4. **把网盘添加到手机桌面（像 App 一样用）**：
   - **iPhone (Safari)**：打开网盘后点底部中间的 **分享按钮** → 下滑点 **「添加到主屏幕」**。
   - **Android (Chrome / Edge)**：点右上角菜单 **`⋮`** → **「添加到主屏幕」**。

---

## 🌐 进阶 1（强烈推荐）：出门用 4G/5G 随时拿电脑文件

如果你出门在外、不在家里的 Wi-Fi 下也想随时拿电脑文件，用免费的 **Tailscale** 是最省心、最安全的方案（无需公网 IP、无需折腾路由器端口映射，全程点对点加密）：

1. 在电脑和手机上分别安装 [Tailscale](https://tailscale.com/download)（iPhone 需在 App Store 下载，Android 可在官网或 Google Play 下载）。
2. 两端登录**同一个账号**（支持 GitHub / Google / Microsoft 账号直接登录），打开连接开关。
3. 在电脑的 Tailscale 托盘图标里复制你电脑的 Tailscale 内网 IP（格式是 `100.x.x.x`）。
4. 手机切到 4G/5G 流量，浏览器打开 **`http://100.x.x.x:8090`**，就能像在家里一样直接访问电脑文件！
5. **开启安全锁**：确认 Tailscale 能正常访问后，推荐在网盘 **设置 → 安全** 中打开 **「仅允许本机与 Tailscale 内网访问」**，这样就算以后电脑连了咖啡馆/酒店的陌生 Wi-Fi，同局域网里的别人也完全打不开你的网盘。

---

## 🛠️ 进阶 2（可选）：开机无黑框自启 & 个性化外观

### 1. 不弹黑框后台运行 + 开机自启（Windows）
- 手动后台启动：直接双击根目录的 **`start_silent.vbs`**，不会弹出黑色命令行窗口。
- 设置开机自启：按键盘 **`Win + R`** → 输入 `shell:startup` 回车 → 把 `start_silent.vbs` 的**快捷方式**拖进这个文件夹，以后每次开机网盘就自动在后台就绪。

### 2. 自定义登录壁纸与桌面图标
- **换登录背景壁纸**：把你喜欢的图片转成 WebP 格式命名为 `login_bg.webp`，放到 `pcfileweb/` 目录下，刷新页面即可生效。
- **换手机主屏幕图标**：把正方形图标命名为 `custom_icon.png`，放到 `pcfileweb/` 目录下即可。

---

## ☁️ 进阶 3（可选）：云端离线备用端 & AstrBot 机器人联动

> 没有云服务器或不想折腾机器人的朋友，**可以完全忽略本节**，上面的核心网盘已经 100% 独立可用。

### A. 搭配轻量云服务器实现「电脑关机不白屏」与一键迁移
如果你有一台 Linux 云服务器（Ubuntu 22.04/24.04 或 Debian 12+），可以直接使用内置的一键部署与迁移脚本：
1. **全新服务器一键装机**：克隆仓库后执行：
   ```bash
   sudo bash deploy/deploy_server.sh --pc-ip <你的电脑Tailscale_IP>
   ```
   脚本会自动安装 Python3/Pillow/Nginx、配置 `cloud-fs.service` 和主备反代、拉起 `tailscale serve --bg --yes 8090` 免证书 HTTPS 并完成健康校验。
2. **日后换服务器一键搬家**：
   - 在旧服务器打包照片、摄影日记/补参元数据（`gallery_meta.json`）、登录配置与程序：
     ```bash
     sudo bash deploy/migrate_backup.sh
     ```
   - 把生成的 `darkroom_migration_*.tar.gz` 传到新服务器，一条命令原样恢复：
     ```bash
     sudo bash deploy/deploy_server.sh --backup /root/darkroom_migration_xxx.tar.gz
     ```
   - 最后把电脑 `pcfileweb/config.json` 里的 `cloud_fs_url` 改为新服务器的 Tailscale IP 即可。

### B. 搭配 AstrBot AI/QQ 机器人插件
`astrbot_plugin_cloud_pc_assistant/` 是配套的 AstrBot 插件，支持在聊天窗口里直接发送指令远程截屏、同步剪贴板、双向传文件、网页总结、记账与学习卡片等。
- 将 `astrbot_plugin_cloud_pc_assistant/` 文件夹压缩为 `.zip`，在 AstrBot WebUI 的插件管理页面上传安装；
- 在插件设置里填入你电脑的 `pc_web_url`（如 `http://100.x.x.x:8090`）、网盘密码及管理员 QQ 号即可启用。

---

## ❓ 新手常见问题（FAQ）

<details>
<summary><b>1. 双击 start.bat 提示 'python' 不是内部或外部命令怎么办？</b></summary>

说明安装 Python 时漏勾了环境变量。重新运行 Python 安装包，选择 `Modify` 或重新安装，确保勾选底部的 **`Add python.exe to PATH`** 后再双击 `start.bat`。
</details>

<details>
<summary><b>2. 电脑能打开 http://127.0.0.1:8090，但手机打不开怎么办？</b></summary>

按顺序检查 3 点：
1. 手机和电脑是否连在**同一个 Wi-Fi**（或者两端都打开了 Tailscale）；
2. 是否以**管理员身份**运行过一次 `allow_firewall_8090.bat` 放行 8090 端口；
3. 如果手机开了全局代理/VPN，先临时关闭或将局域网 IP 加入直连规则。
</details>

<details>
<summary><b>3. 忘记登录密码怎么办？</b></summary>

打开 `pcfileweb/config.json`，把 `"password_hash"` 后面的内容清空改成 `""` 并保存，重新运行 `start.bat`，程序会自动为你重新生成一个新的 12 位随机密码并写入 `pcfileweb/initial_password.txt`。
</details>

<details>
<summary><b>4. 别人能看到我的文件吗？安全吗？</b></summary>

- **切勿直接把 8090 端口映射到公网 IP**！推荐仅在自家局域网或通过 Tailscale 加密内网访问。
- 请务必修改强密码，且不要把本地生成的 `config.json`、`sessions.json`、`initial_password.txt` 分享给他人或上传到公开仓库。
</details>

---

## 📂 项目目录一览

```text
pc-mobile-drive/
├── pcfileweb/                          # 核心手机网盘与暗房画廊前后端
│   ├── server.py                       # FastAPI 后端服务（含 RAW 解析与本地缓存）
│   ├── index.html                      # 移动优先网盘前端界面
│   ├── gallery.html                    # 私人暗房摄影画廊前端（EXIF/水印/直方图）
│   ├── config.example.json             # 配置文件参考模板
│   └── cloud_fs_standby.py             # 可选：云端离线备用与 24h 画廊服务
├── astrbot_plugin_cloud_pc_assistant/  # 可选：AstrBot 机器人联动插件
├── deploy/                             # 可选：一键迁移打包 (migrate_backup.sh)、一键部署 (deploy_server.sh)、Nginx 与 Systemd 模板
├── requirements.txt                    # Python 依赖清单
├── start.bat                           # Windows 一键启动脚本
├── start_silent.vbs                    # Windows 后台无黑框启动脚本
├── allow_firewall_8090.bat             # Windows 防火墙 8090 端口放行脚本
└── LICENSE                             # MIT 开源协议
```

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。如果这个小工具帮到你了，欢迎点一个 **Star ⭐**！
