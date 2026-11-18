#!/usr/bin/env bash
# 腾讯云轻量应用服务器（Ubuntu 24.04）上把「生成端」跑成常驻服务。
#
# 注意：公网图谱端不需要这个脚本——它只是静态文件，
# 用 deploy/pack.sh --gallery 打包 + nginx 就够了，服务器上不需要 Python 和凭证。
# 这个脚本是给「不想占着本机常开、把生成也放服务器」的场景用的。
#
#   用法（在项目根目录执行）：
#     bash deploy/lighthouse.sh '你的访问口令' [端口]
#
# 做的事：装系统依赖 → 建 .venv → 装 Python 依赖 → 写 systemd 服务 → 开机自启。
# 建议镜像：Ubuntu 24.04（自带 Python 3.12，符合 SKILL.md 的 3.11–3.13 要求）。
set -euo pipefail

ACCESS_KEY="${1:-}"
PORT="${2:-80}"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE="life-probe"

if [ -z "$ACCESS_KEY" ]; then
  echo "必须给一个访问口令，否则任何人都能点按钮消耗你的生成额度："
  echo "  bash deploy/lighthouse.sh '我的口令'"
  exit 1
fi

echo "==> 项目目录：$PROJECT_DIR"
echo "==> 端口：$PORT"

PY=""
for candidate in python3.13 python3.12 python3.11; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done
if [ -z "$PY" ]; then
  echo "==> 没找到 3.11+，安装 python3 / venv"
  sudo apt-get update -y
  sudo apt-get install -y python3 python3-venv python3-pip curl
  PY=python3
fi
echo "==> Python：$($PY --version)"

echo "==> 建虚拟环境并装依赖"
"$PY" -m venv "$PROJECT_DIR/.venv"
"$PROJECT_DIR/.venv/bin/pip" install --upgrade pip -q
"$PROJECT_DIR/.venv/bin/pip" install -r "$PROJECT_DIR/requirements.txt" -q
"$PROJECT_DIR/.venv/bin/pip" list | grep -Ei "numpy|pillow|requests"

echo "==> 写凭证文件（仅本机可读）"
ENV_FILE="/etc/${SERVICE}.env"
sudo install -m 600 -o root -g root /dev/null "$ENV_FILE"
{
  echo "LIFE_ACCESS_KEY=${ACCESS_KEY}"
  if [ -n "${TENCENTCLOUD_SECRET_ID:-}" ]; then
    echo "TENCENTCLOUD_SECRET_ID=${TENCENTCLOUD_SECRET_ID}"
    echo "TENCENTCLOUD_SECRET_KEY=${TENCENTCLOUD_SECRET_KEY}"
    [ -n "${TENCENTCLOUD_REGION:-}" ] && echo "TENCENTCLOUD_REGION=${TENCENTCLOUD_REGION}"
  fi
} | sudo tee "$ENV_FILE" >/dev/null
sudo chmod 600 "$ENV_FILE"

echo "==> 写 systemd 服务"
sudo tee "/etc/systemd/system/${SERVICE}.service" >/dev/null <<UNIT
[Unit]
Description=LIFE PROBE bridge (static + insect-multiview-rig pipeline)
After=network.target

[Service]
Type=simple
WorkingDirectory=${PROJECT_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${PROJECT_DIR}/.venv/bin/python ${PROJECT_DIR}/tools/bridge.py --host 0.0.0.0 --port ${PORT}
Restart=always
RestartSec=3
StandardOutput=append:${PROJECT_DIR}/work/bridge.log
StandardError=append:${PROJECT_DIR}/work/bridge.log

[Install]
WantedBy=multi-user.target
UNIT

mkdir -p "$PROJECT_DIR/work"
sudo systemctl daemon-reload
sudo systemctl enable --now "$SERVICE"
sleep 2
sudo systemctl --no-pager --lines=12 status "$SERVICE" || true

echo
echo "==> 自检"
curl -s "http://127.0.0.1:${PORT}/api/health" || echo "（健康检查没通，先看 work/bridge.log）"
echo
echo "完成。接下来："
echo "  1. 轻量服务器控制台 → 防火墙 → 放通 ${PORT} 端口"
echo "  2. 浏览器打开 http://<公网IP>:${PORT}/?key=${ACCESS_KEY}"
echo "  3. 日志：tail -f ${PROJECT_DIR}/work/bridge.log"
echo
echo "改密钥后重启：sudo nano /etc/${SERVICE}.env && sudo systemctl restart ${SERVICE}"
