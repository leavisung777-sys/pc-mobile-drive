#!/usr/bin/env bash
# ==============================================================================
# Darkroom Gallery & Cloud Drive - One-Command Server Deploy / Restore Script
# Works on any Ubuntu 22.04/24.04 or Debian 12+ server (domestic or overseas).
#
# Mode A (Migrate from old server backup):
#   sudo bash deploy_server.sh --backup /root/darkroom_migration_xxx.tar.gz
#
# Mode B (Fresh install on a brand-new server):
#   sudo bash deploy_server.sh --pc-ip <YOUR_PC_TAILSCALE_IP>
# ==============================================================================
set -euo pipefail

APP_DIR="/opt/qqbot"
WEB_DIR="/opt/qqbot/web_standby"
ROOT_DIR="/opt/qqbot/shared/cloud_workspace"
CLOUD_PORT="8091"
GATEWAY_PORT="8090"

BACKUP_TAR=""
SRC_DIR=""
PC_TS_IP=""
TS_HOSTNAME=""
CUSTOM_TOKEN=""
SKIP_TAILSCALE=0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
用法:
  sudo bash deploy_server.sh [选项]

常用场景:
  1) 从旧服务器迁移恢复 (推荐):
     sudo bash deploy_server.sh --backup /root/darkroom_migration_xxx.tar.gz

  2) 空白新服务器全新安装:
     sudo bash deploy_server.sh --pc-ip <电脑Tailscale_IP>

选项:
  --backup <tar.gz>     旧服务器 migrate_backup.sh 生成的迁移压缩包
  --src-dir <目录>      指定含 cloud_fs_standby.py / gallery.html / index.html 的源码目录
  --pc-ip <IP>          笔记本/电脑的 Tailscale IP (留空则自动从备份读取，或走纯云端模式)
  --hostname <名称>     设置新服务器 Tailscale 节点名 (例如 my-gallery)
  --token <密钥>        手动指定 CLOUD_FS_TOKEN (迁移模式默认保留旧密钥，全新安装默认自动生成)
  --skip-tailscale      跳过 Tailscale 安装与 serve 配置 (仅配本地 Nginx 8090 + 8091)
  -h, --help            显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --backup) BACKUP_TAR="$2"; shift 2 ;;
    --src-dir) SRC_DIR="$2"; shift 2 ;;
    --pc-ip) PC_TS_IP="$2"; shift 2 ;;
    --hostname) TS_HOSTNAME="$2"; shift 2 ;;
    --token) CUSTOM_TOKEN="$2"; shift 2 ;;
    --skip-tailscale) SKIP_TAILSCALE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1"; usage; exit 1 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行: sudo bash $0 $*"
  exit 1
fi

if [[ -n "$BACKUP_TAR" && ! -f "$BACKUP_TAR" ]]; then
  echo "[错误] 找不到备份文件: $BACKUP_TAR"
  exit 1
fi

# Auto-detect local repo source directory if --src-dir not given
if [[ -z "$SRC_DIR" ]]; then
  for cand in \
    "$SCRIPT_DIR/../pcfileweb" \
    "$SCRIPT_DIR/.." \
    "$SCRIPT_DIR"; do
    if [[ -f "$cand/cloud_fs_standby.py" && -f "$cand/gallery.html" ]]; then
      SRC_DIR="$(cd "$cand" && pwd)"
      break
    fi
  done
fi

echo "============================================================"
echo "  暗黑画廊 & 云盘 一键部署 / 迁移恢复工具"
echo "============================================================"

# 1. Install minimal system dependencies (Python3 + Pillow/WebP + Nginx)
echo "[1/7] 检查并安装系统依赖 (python3, python3-pil, nginx)..."
NEED_PKGS=()
command -v python3 >/dev/null 2>&1 || NEED_PKGS+=(python3)
python3 -c "import PIL" 2>/dev/null || NEED_PKGS+=(python3-pil)
command -v nginx >/dev/null 2>&1 || NEED_PKGS+=(nginx-light)
command -v curl >/dev/null 2>&1 || NEED_PKGS+=(curl)

if [[ ${#NEED_PKGS[@]} -gt 0 ]]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq "${NEED_PKGS[@]}"
  echo "  [OK] 已安装: ${NEED_PKGS[*]}"
else
  echo "  [OK] 系统依赖已就绪"
fi

# Verify WebP support in Pillow
if python3 -c "from PIL import features; assert features.check('webp')" 2>/dev/null; then
  echo "  [OK] Pillow WebP 加速支持正常"
else
  echo "  [提示] Pillow 未启用 WebP，画廊将自动回退 JPEG 缩略图"
fi

# 2. Prepare directories
echo "[2/7] 初始化目录结构..."
mkdir -p "$APP_DIR" "$WEB_DIR/.gallery_cache" "$ROOT_DIR/摄影画廊"

# 3. Restore from backup archive OR copy from repo source
TMP_UNPACK=""
cleanup() { [[ -n "$TMP_UNPACK" ]] && rm -rf "$TMP_UNPACK"; }
trap cleanup EXIT

RESTORED_TOKEN=""

if [[ -n "$BACKUP_TAR" ]]; then
  echo "[3/7] 正在解压并恢复迁移备份包: $BACKUP_TAR ..."
  TMP_UNPACK="$(mktemp -d /tmp/darkroom_restore.XXXXXX)"
  tar -xzf "$BACKUP_TAR" -C "$TMP_UNPACK"

  # Code from backup (can be overridden by newer --src-dir if user explicitly passed it)
  if [[ -f "$TMP_UNPACK/code/cloud_fs_standby.py" ]]; then
    cp -f "$TMP_UNPACK/code/cloud_fs_standby.py" "$APP_DIR/cloud_fs.py"
  fi
  for f in index.html gallery.html custom_icon.png login_bg.webp; do
    if [[ -f "$TMP_UNPACK/web/$f" ]]; then
      cp -f "$TMP_UNPACK/web/$f" "$WEB_DIR/$f"
    fi
  done

  # Restore critical stateful metadata
  if [[ -f "$TMP_UNPACK/state/gallery_meta.json" ]]; then
    cp -f "$TMP_UNPACK/state/gallery_meta.json" "$WEB_DIR/.gallery_cache/gallery_meta.json"
    echo "  [OK] 已恢复 gallery_meta.json (日记 / 精选 / 封面 / 补全 EXIF)"
  fi
  for sf in standby_config.json cloud_clipboard.json activity.json; do
    if [[ -f "$TMP_UNPACK/state/$sf" ]]; then
      cp -f "$TMP_UNPACK/state/$sf" "$WEB_DIR/$sf"
    fi
  done
  [[ -f "$WEB_DIR/standby_config.json" ]] && echo "  [OK] 已恢复 standby_config.json (原登录密码保持不变)"

  # Restore photos & cloud workspace
  if [[ -d "$TMP_UNPACK/workspace" ]]; then
    shopt -s dotglob nullglob
    for item in "$TMP_UNPACK/workspace"/*; do
      cp -a "$item" "$ROOT_DIR/"
    done
    shopt -u dotglob nullglob
    P_CNT="$(find "$ROOT_DIR/摄影画廊" -type f 2>/dev/null | wc -l | tr -d ' ')"
    echo "  [OK] 已恢复摄影画廊文件 ${P_CNT} 个"
  fi

  # Extract old token & PC IP hint if not overridden
  if [[ -f "$TMP_UNPACK/config/cloud_fs.env" ]]; then
    RESTORED_TOKEN="$(grep -E '^CLOUD_FS_TOKEN=' "$TMP_UNPACK/config/cloud_fs.env" | head -n 1 | cut -d= -f2- | tr -d '\r"' || true)"
  fi
  if [[ -z "$PC_TS_IP" && -f "$TMP_UNPACK/config/pc_tailscale_ip.txt" ]]; then
    PC_TS_IP="$(tr -d ' \r\n' < "$TMP_UNPACK/config/pc_tailscale_ip.txt")"
    echo "  [OK] 自动沿用备份中的电脑 Tailscale IP: $PC_TS_IP"
  fi
else
  echo "[3/7] 全新安装模式：部署程序与画廊前端..."
fi

# Overlay latest code if SRC_DIR is available and either fresh install or missing in backup
if [[ -n "$SRC_DIR" ]]; then
  if [[ ! -f "$APP_DIR/cloud_fs.py" || -z "$BACKUP_TAR" ]]; then
    cp -f "$SRC_DIR/cloud_fs_standby.py" "$APP_DIR/cloud_fs.py"
  fi
  for f in index.html gallery.html custom_icon.png login_bg.webp; do
    if [[ -f "$SRC_DIR/$f" && ( ! -f "$WEB_DIR/$f" || -z "$BACKUP_TAR" ) ]]; then
      cp -f "$SRC_DIR/$f" "$WEB_DIR/$f"
    fi
  done
fi

if [[ ! -f "$APP_DIR/cloud_fs.py" || ! -f "$WEB_DIR/gallery.html" ]]; then
  echo "[错误] 缺少 cloud_fs.py 或 gallery.html。请提供 --backup 或 --src-dir 指向代码目录。"
  exit 1
fi

# Strip CRLF if files came from Windows
sed -i 's/\r$//' "$APP_DIR/cloud_fs.py"

# 4. Configure CLOUD_FS_TOKEN & systemd unit
echo "[4/7] 配置 cloud-fs.service 后台服务..."
FINAL_TOKEN="${CUSTOM_TOKEN:-$RESTORED_TOKEN}"
if [[ -z "$FINAL_TOKEN" && -f "$APP_DIR/cloud_fs.env" ]]; then
  FINAL_TOKEN="$(grep -E '^CLOUD_FS_TOKEN=' "$APP_DIR/cloud_fs.env" | head -n 1 | cut -d= -f2- | tr -d '\r"' || true)"
fi
if [[ -z "$FINAL_TOKEN" ]]; then
  FINAL_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  echo "  [OK] 已自动生成新的 48 位随机 CLOUD_FS_TOKEN"
else
  echo "  [OK] 已保留现有 CLOUD_FS_TOKEN (电脑端无需更换 Token)"
fi

cat > "$APP_DIR/cloud_fs.env" <<EOF
CLOUD_FS_ROOT=${ROOT_DIR}
CLOUD_WEB_DIR=${WEB_DIR}
CLOUD_FS_PORT=${CLOUD_PORT}
CLOUD_FS_TOKEN=${FINAL_TOKEN}
EOF
chmod 600 "$APP_DIR/cloud_fs.env"

cat > /etc/systemd/system/cloud-fs.service <<EOF
[Unit]
Description=Darkroom Gallery & Cloud Standby Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/cloud_fs.env
ExecStart=/usr/bin/python3 ${APP_DIR}/cloud_fs.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable cloud-fs.service
systemctl restart cloud-fs.service
sleep 1

# 5. Configure Nginx reverse proxy on port 8090
echo "[5/7] 配置 Nginx 网关反向代理 (端口 ${GATEWAY_PORT})..."
NGINX_AVAIL="/etc/nginx/sites-available/darkroom_gateway.conf"
NGINX_ENABLED="/etc/nginx/sites-enabled/darkroom_gateway.conf"

if [[ -n "$PC_TS_IP" ]]; then
  cat > "$NGINX_AVAIL" <<EOF
upstream pc_drive_backend {
    server ${PC_TS_IP}:8090 max_fails=1 fail_timeout=3s;
    server 127.0.0.1:${CLOUD_PORT} backup;
}

server {
    listen ${GATEWAY_PORT};
    server_name _;

    client_max_body_size 2048M;
    proxy_request_buffering off;

    # Darkroom Gallery direct to local 24h cloud-fs for lowest latency
    location ~ ^/(gallery/?|api/gallery/) {
        proxy_pass http://127.0.0.1:${CLOUD_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_connect_timeout 3s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    # PC Drive + PC Sync Studio routes to laptop when online, auto-fallback to cloud standby
    location / {
        proxy_pass http://pc_drive_backend;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_connect_timeout 2s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
EOF
  echo "  [OK] Nginx 双活模式: 画廊直连本机 ${CLOUD_PORT}，其余优先转发电脑 ${PC_TS_IP}:8090（离线自动兜底）"
else
  cat > "$NGINX_AVAIL" <<EOF
server {
    listen ${GATEWAY_PORT};
    server_name _;

    client_max_body_size 2048M;
    proxy_request_buffering off;

    location / {
        proxy_pass http://127.0.0.1:${CLOUD_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_connect_timeout 3s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
EOF
  echo "  [OK] Nginx 纯云端模式: 全部流量由本机 ${CLOUD_PORT} 独立承载"
fi

# Disable conflicting older gateway symlinks if present
for old_link in /etc/nginx/sites-enabled/*gateway*; do
  [[ -L "$old_link" && "$old_link" != "$NGINX_ENABLED" ]] && rm -f "$old_link"
done
ln -sf "$NGINX_AVAIL" "$NGINX_ENABLED"
nginx -t
systemctl enable nginx
systemctl reload nginx

# 6. Tailscale check & HTTPS Serve
NEW_TS_IP=""
NEW_TS_DNS=""
if [[ "$SKIP_TAILSCALE" -eq 0 ]]; then
  echo "[6/7] 检查 Tailscale 与免证书 HTTPS 入口..."
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "  正在安装 Tailscale..."
    curl -fsSL https://tailscale.com/install.sh | sh
  fi
  if tailscale ip -4 >/dev/null 2>&1; then
    NEW_TS_IP="$(tailscale ip -4 | head -n 1 | tr -d ' \r\n')"
    if [[ -n "$TS_HOSTNAME" ]]; then
      tailscale set --hostname="$TS_HOSTNAME" >/dev/null 2>&1 || true
    fi
    tailscale serve --bg --yes "${GATEWAY_PORT}" >/dev/null 2>&1 || true
    NEW_TS_DNS="$(tailscale status --json 2>/dev/null | python3 -c "import sys,json; d=json.load(sys.stdin); print((d.get('Self',{}).get('DNSName') or '').rstrip('.'))" 2>/dev/null || true)"
    echo "  [OK] Tailscale 已在线: IP=${NEW_TS_IP}  HTTPS=https://${NEW_TS_DNS:-<你的ts域名>}"
  else
    echo "  [提示] Tailscale 尚未登录！请稍后执行以下 2 条命令完成接入:"
    if [[ -n "$TS_HOSTNAME" ]]; then
      echo "         tailscale up --hostname=${TS_HOSTNAME}"
    else
      echo "         tailscale up"
    fi
    echo "         tailscale serve --bg --yes ${GATEWAY_PORT}"
  fi
else
  echo "[6/7] 已按参数跳过 Tailscale 配置"
fi

# 7. Automated health verification
echo "[7/7] 执行本地与网关健康检查..."
IDX_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${CLOUD_PORT}/")"
GAL_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${CLOUD_PORT}/gallery")"
SW_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${CLOUD_PORT}/sw.js")"
GW_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${GATEWAY_PORT}/gallery")"

echo "  CLOUD_INDEX=${IDX_CODE}  CLOUD_GALLERY=${GAL_CODE}  SW=${SW_CODE}  NGINX_GATEWAY=${GW_CODE}"
if [[ "$IDX_CODE" != "200" || "$GAL_CODE" != "200" || "$GW_CODE" != "200" ]]; then
  echo "[警告] 有检查项非 200，请查看日志: journalctl -u cloud-fs -n 40 --no-pager"
  exit 1
fi

echo ""
echo "============================================================"
echo "  暗黑画廊 & 云盘部署完成！"
echo "============================================================"
if [[ -n "$NEW_TS_DNS" ]]; then
  echo "  手机/电脑访问入口 : https://${NEW_TS_DNS}/gallery"
fi
if [[ -n "$NEW_TS_IP" ]]; then
  echo "  新服务器 Tailscale IP : ${NEW_TS_IP}"
  echo ""
  echo "  电脑端只需修改 pcfileweb/config.json 这一行:"
  echo "    \"cloud_fs_url\": \"http://${NEW_TS_IP}:${CLOUD_PORT}\""
else
  echo "  登录 Tailscale 后，把电脑 config.json 里的 cloud_fs_url 改为:"
  echo "    \"cloud_fs_url\": \"http://<新服务器Tailscale_IP>:${CLOUD_PORT}\""
fi
if [[ -z "$RESTORED_TOKEN" && -z "$CUSTOM_TOKEN" ]]; then
  echo "  (全新安装生成了新 Token，如需同步到电脑 config.json，可在 /opt/qqbot/cloud_fs.env 查看)"
fi
echo "============================================================"
