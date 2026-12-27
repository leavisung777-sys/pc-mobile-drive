#!/usr/bin/env bash
set -euo pipefail

BACKUP_TAR="${1:-./cloud_backup_latest.tar.gz}"
if [[ ! -f "$BACKUP_TAR" ]]; then
  echo "用法: bash restore_cloud.sh /path/to/cloud_backup_latest.tar.gz"
  exit 1
fi

echo "[1/5] 解压备份到根目录 (/opt/qqbot, systemd, nginx)..."
tar -xzpf "$BACKUP_TAR" -C /

echo "[2/5] 检查并安装基础依赖 (nginx-light, python3-pil)..."
if ! command -v nginx >/dev/null 2>&1 || ! python3 -c "import PIL" 2>/dev/null; then
  apt-get update -qq && apt-get install -y nginx-light python3-pil
fi

echo "[3/5] 恢复 cloud-fs 服务与 nginx 反向代理..."
systemctl daemon-reload
systemctl enable --now cloud-fs.service
if [[ -f /etc/nginx/sites-available/pc_mobile_drive_gateway ]]; then
  ln -sf /etc/nginx/sites-available/pc_mobile_drive_gateway /etc/nginx/sites-enabled/pc_mobile_drive_gateway
  nginx -t && systemctl reload nginx
fi

echo "[4/5] 启动 AstrBot + LLBot Docker 容器..."
cd /opt/qqbot
docker compose up -d

echo "[5/5] 恢复完成！"
echo "接下来只需在新服务器完成最后 2 步："
echo "  1) tailscale up --hostname=my-drive && tailscale serve --bg --yes 8090"
echo "  2) 打开 http://<新服务器Tailscale_IP>:3080 重新扫码登录一次 QQ"
echo "  3) 把电脑 pcfileweb/config.json 里的旧 Tailscale IP 改为新 IP"
