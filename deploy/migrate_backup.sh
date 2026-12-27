#!/usr/bin/env bash
# ==============================================================================
# Darkroom Gallery & Cloud Drive - One-Command Migration Backup Script
# Run on the OLD Linux server to pack code, photos, diaries/EXIF metadata,
# login credentials, and service configs into one portable .tar.gz archive.
# ==============================================================================
set -euo pipefail

APP_DIR="/opt/qqbot"
WEB_DIR="/opt/qqbot/web_standby"
ROOT_DIR="/opt/qqbot/shared/cloud_workspace"
SERVICE_FILE="/etc/systemd/system/cloud-fs.service"
GALLERY_ONLY=0
OUT_FILE="/root/darkroom_migration_$(date +%Y%m%d_%H%M%S).tar.gz"

usage() {
  cat <<'EOF'
用法:
  sudo bash migrate_backup.sh [选项]

选项:
  --out <路径>          输出压缩包路径 (默认: /root/darkroom_migration_时间戳.tar.gz)
  --gallery-only        仅打包「摄影画廊」目录，跳过其他普通云盘文件
  --app-dir <路径>      后端程序目录 (默认: /opt/qqbot)
  --web-dir <路径>      前端静态与元数据目录 (默认: /opt/qqbot/web_standby)
  --root-dir <路径>     云盘工作区根目录 (默认: /opt/qqbot/shared/cloud_workspace)
  -h, --help            显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT_FILE="$2"; shift 2 ;;
    --gallery-only) GALLERY_ONLY=1; shift ;;
    --app-dir) APP_DIR="$2"; shift 2 ;;
    --web-dir) WEB_DIR="$2"; shift 2 ;;
    --root-dir) ROOT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1"; usage; exit 1 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行: sudo bash $0 $*"
  exit 1
fi

TMP_STAGE="$(mktemp -d /tmp/darkroom_migrate_stage.XXXXXX)"
cleanup() { rm -rf "$TMP_STAGE"; }
trap cleanup EXIT

mkdir -p "$TMP_STAGE/code" "$TMP_STAGE/web" "$TMP_STAGE/state" "$TMP_STAGE/config/nginx" "$TMP_STAGE/workspace"

echo "============================================================"
echo "  暗黑画廊 & 云盘 一键迁移打包工具"
echo "============================================================"

# 1. Backend code
echo "[1/5] 收集云端后端与前端静态文件..."
if [[ -f "$APP_DIR/cloud_fs.py" ]]; then
  cp -p "$APP_DIR/cloud_fs.py" "$TMP_STAGE/code/cloud_fs_standby.py"
elif [[ -f "$APP_DIR/cloud_fs_standby.py" ]]; then
  cp -p "$APP_DIR/cloud_fs_standby.py" "$TMP_STAGE/code/cloud_fs_standby.py"
else
  echo "  [警告] 未在 $APP_DIR 找到 cloud_fs.py，新机部署时请配合代码仓库恢复。"
fi

for f in index.html gallery.html custom_icon.png login_bg.webp; do
  if [[ -f "$WEB_DIR/$f" ]]; then
    cp -p "$WEB_DIR/$f" "$TMP_STAGE/web/$f"
  fi
done

# 2. Critical stateful metadata (diaries, EXIF overrides, favorites, cover, login password hash)
echo "[2/5] 收集画廊灵魂元数据与登录配置..."
HAS_GALLERY_META=0
HAS_STANDBY_CFG=0
if [[ -f "$WEB_DIR/.gallery_cache/gallery_meta.json" ]]; then
  cp -p "$WEB_DIR/.gallery_cache/gallery_meta.json" "$TMP_STAGE/state/gallery_meta.json"
  HAS_GALLERY_META=1
  echo "  [OK] 已包含 gallery_meta.json (摄影日记 / 精选收藏 / 封面 / 补全的 EXIF 参数)"
else
  echo "  [提示] 未发现 gallery_meta.json (可能尚未写过日记或补参)"
fi

if [[ -f "$WEB_DIR/standby_config.json" ]]; then
  cp -p "$WEB_DIR/standby_config.json" "$TMP_STAGE/state/standby_config.json"
  HAS_STANDBY_CFG=1
  echo "  [OK] 已包含 standby_config.json (原登录密码哈希与会话密钥)"
fi

for sf in cloud_clipboard.json activity.json; do
  if [[ -f "$WEB_DIR/$sf" ]]; then
    cp -p "$WEB_DIR/$sf" "$TMP_STAGE/state/$sf"
  fi
done

# 3. Extract service env & Nginx gateway config (for auto-restore on new server)
echo "[3/5] 导出 systemd 服务环境变量与 Nginx 网关配置..."
ENV_OUT="$TMP_STAGE/config/cloud_fs.env"
: > "$ENV_OUT"
chmod 600 "$ENV_OUT"

if [[ -f "$APP_DIR/cloud_fs.env" ]]; then
  cp -p "$APP_DIR/cloud_fs.env" "$ENV_OUT"
fi

if [[ -f "$SERVICE_FILE" ]]; then
  cp -p "$SERVICE_FILE" "$TMP_STAGE/config/cloud-fs.service"
  # Parse Environment="KEY=VAL" or Environment=KEY=VAL lines if cloud_fs.env was empty
  if [[ ! -s "$ENV_OUT" ]]; then
    grep -E '^\s*Environment=' "$SERVICE_FILE" \
      | sed -E 's/^\s*Environment=//; s/^"//; s/"$//' >> "$ENV_OUT" || true
  fi
fi

# Extract PC Tailscale IP from existing nginx config if present
PC_TS_IP_HINT=""
for nconf in /etc/nginx/sites-available/* /etc/nginx/conf.d/*.conf; do
  [[ -f "$nconf" ]] || continue
  if grep -qE '(8091|api/gallery|pc_drive_backend)' "$nconf" 2>/dev/null; then
    cp -p "$nconf" "$TMP_STAGE/config/nginx/$(basename "$nconf")"
    if [[ -z "$PC_TS_IP_HINT" ]]; then
      PC_TS_IP_HINT="$(grep -Eo '100\.[0-9]+\.[0-9]+\.[0-9]+:8090' "$nconf" | head -n 1 | cut -d: -f1 || true)"
    fi
  fi
done
if [[ -n "$PC_TS_IP_HINT" ]]; then
  echo "$PC_TS_IP_HINT" > "$TMP_STAGE/config/pc_tailscale_ip.txt"
  echo "  [OK] 已记录笔记本 Tailscale IP (用于新机自动生成 Nginx 故障转移规则)"
fi

# 4. Copy photos / cloud workspace (excluding transient staging & chunk dirs)
echo "[4/5] 打包照片与云盘数据..."
PHOTO_COUNT=0
if [[ "$GALLERY_ONLY" -eq 1 ]]; then
  if [[ -d "$ROOT_DIR/摄影画廊" ]]; then
    cp -a "$ROOT_DIR/摄影画廊" "$TMP_STAGE/workspace/"
    PHOTO_COUNT="$(find "$TMP_STAGE/workspace/摄影画廊" -type f | wc -l | tr -d ' ')"
    echo "  [OK] 仅画廊模式：已收集摄影画廊文件 ${PHOTO_COUNT} 个"
  else
    echo "  [警告] 未找到目录: $ROOT_DIR/摄影画廊"
  fi
else
  if [[ -d "$ROOT_DIR" ]]; then
    # Copy everything except transient chunk/backup dirs
    shopt -s dotglob nullglob
    for item in "$ROOT_DIR"/*; do
      bn="$(basename "$item")"
      case "$bn" in
        .upload_chunks|系统备份|*.tmp) continue ;;
      esac
      cp -a "$item" "$TMP_STAGE/workspace/"
    done
    shopt -u dotglob nullglob
    if [[ -d "$TMP_STAGE/workspace/摄影画廊" ]]; then
      PHOTO_COUNT="$(find "$TMP_STAGE/workspace/摄影画廊" -type f | wc -l | tr -d ' ')"
    fi
    TOTAL_WS_FILES="$(find "$TMP_STAGE/workspace" -type f | wc -l | tr -d ' ')"
    echo "  [OK] 完整云盘模式：共收集文件 ${TOTAL_WS_FILES} 个（其中摄影画廊 ${PHOTO_COUNT} 个）"
  else
    echo "  [警告] 未找到云盘根目录: $ROOT_DIR"
  fi
fi

# 5. Write manifest & build final tarball
cat > "$TMP_STAGE/MANIFEST.txt" <<EOF
created_at=$(date -Iseconds)
source_host=$(hostname)
gallery_only=${GALLERY_ONLY}
photo_count=${PHOTO_COUNT}
has_gallery_meta=${HAS_GALLERY_META}
has_standby_config=${HAS_STANDBY_CFG}
EOF

echo "[5/5] 正在压缩生成迁移包: $OUT_FILE ..."
mkdir -p "$(dirname "$OUT_FILE")"
tar -czf "$OUT_FILE" -C "$TMP_STAGE" .
chmod 600 "$OUT_FILE"

SIZE_H="$(du -h "$OUT_FILE" | cut -f1)"
SHA256_VAL="$(sha256sum "$OUT_FILE" | awk '{print $1}')"

echo ""
echo "============================================================"
echo "  打包完成！"
echo "============================================================"
echo "  文件位置 : $OUT_FILE"
echo "  文件大小 : $SIZE_H"
echo "  SHA256   : $SHA256_VAL"
echo "  画廊文件 : ${PHOTO_COUNT} 个"
echo "  日记/参数: $( [[ $HAS_GALLERY_META -eq 1 ]] && echo '已包含 (gallery_meta.json)' || echo '无' )"
echo "  登录配置 : $( [[ $HAS_STANDBY_CFG -eq 1 ]] && echo '已包含 (standby_config.json)' || echo '无' )"
echo ""
echo "下一步 (把压缩包传到新服务器后，在新服务器执行):"
echo "  scp $OUT_FILE root@<新服务器IP>:/root/"
echo "  # 登录新服务器后一键恢复:"
echo "  sudo bash deploy_server.sh --backup /root/$(basename "$OUT_FILE")"
echo "============================================================"
