#!/usr/bin/env bash
# 把公网图谱页部署成纯静态站点（在服务器上执行，需要 root）。
#
#   scp /tmp/gallery.tar.gz root@<公网IP>:/tmp/
#   ssh root@<公网IP>
#   bash /tmp/static.sh /tmp/gallery.tar.gz            # 用 IP 访问
#   bash /tmp/static.sh /tmp/gallery.tar.gz probe.example.com   # 用域名访问
#
# 做的事：
#   1. 拆掉旧的生成端服务（life-probe systemd）并删除存着 AK/SK 的凭证文件；
#   2. 选监听端口：80 空了就用 80，被别的服务占着（比如微信客服那套）就用 8080，
#      绝不主动杀别人的进程；也可以用 PORT=8081 自己指定；
#   3. 装 nginx（没有才装）；
#   3. 解包到 /var/www/life-probe；
#   4. 预压缩模型，让 nginx 的 gzip_static 直接用，不烧 CPU；
#   5. 写站点配置并 reload，最后自检。
#
# 生成端不在这台机器上跑：这里没有 Python、没有 .venv、没有任何云端凭证。
set -euo pipefail

BUNDLE="${1:-}"
DOMAIN="${2:-_}"
SITE="${SITE:-/var/www/life-probe}"
SERVICE="life-probe"

if [ -z "$BUNDLE" ] || [ ! -f "$BUNDLE" ]; then
  echo "用法：bash deploy/static.sh <gallery.tar.gz> [域名或省略]"
  exit 1
fi
if [ "$(id -u)" != "0" ]; then
  echo "需要 root：sudo bash $0 $*"
  exit 1
fi

echo "==> 1/5 清理旧的生成端服务"
if systemctl list-unit-files 2>/dev/null | grep -q "^${SERVICE}\.service"; then
  systemctl disable --now "$SERVICE" 2>/dev/null || true
  rm -f "/etc/systemd/system/${SERVICE}.service"
  systemctl daemon-reload
  echo "    已停止并删除 ${SERVICE}.service"
else
  echo "    没有旧服务，跳过"
fi
if [ -f /etc/life-probe.env ]; then
  if command -v shred >/dev/null 2>&1; then
    shred -u /etc/life-probe.env
  else
    rm -f /etc/life-probe.env
  fi
  echo "    已删除 /etc/life-probe.env（里面的 AK/SK 不再留在服务器上）"
fi

echo "==> 2/5 选端口并准备 nginx"
port_holders() {
  if command -v ss >/dev/null 2>&1; then
    ss -lntp 2>/dev/null | grep -E ":$1[[:space:]]" || true
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null || true
  fi
}

# 80 优先；如果已经被别的服务占着（比如微信客服那种必须用 80 的），
# 不碰它，换一个端口。绝不主动 kill——那可能是你在跑的另一套业务。
if [ -z "${PORT:-}" ]; then
  PORT=80
  HOLDERS=$(port_holders 80)
  if [ -n "$HOLDERS" ] && ! echo "$HOLDERS" | grep -q 'nginx'; then
    echo "    80 被别的服务占着，不碰它："
    echo "$HOLDERS" | sed 's/^/      /'
    PORT="${ALT_PORT:-8080}"
    echo "    图谱改用 ${PORT}"
  fi
fi
HOLDERS=$(port_holders "$PORT")
if [ -n "$HOLDERS" ] && ! echo "$HOLDERS" | grep -q 'nginx'; then
  echo "    端口 ${PORT} 也被占着；换个空闲端口再跑："
  echo "      PORT=8081 sudo bash $0 $*"
  exit 1
fi
echo "    监听端口：${PORT}"

if ! command -v nginx >/dev/null 2>&1; then
  apt-get update -y
  apt-get install -y nginx gzip curl
else
  echo "    nginx 已安装，跳过"
fi

echo "==> 3/5 部署静态文件到 ${SITE}"
mkdir -p "$SITE"
rm -rf "${SITE}/models"          # 以本地 dist/gallery 为准，避免残留已删掉的标本
tar -xzf "$BUNDLE" -C "$SITE"
if [ ! -f "${SITE}/gallery.html" ]; then
  echo "包里没有 gallery.html，确认一下是不是用 pack.sh --gallery 打的包"
  exit 1
fi
COUNT=$(ls "${SITE}/models" 2>/dev/null | grep -c '\.glb$' || true)
echo "    标本模型：${COUNT} 个"

echo "==> 4/5 预压缩（nginx 直接发 .gz，省 CPU）"
# 用 -c 重定向而不是 gzip -k，BSD / GNU 都认
if [ -d "${SITE}/models" ]; then
  find "${SITE}/models" -type f \( -name '*.glb' -o -name '*.ply' \) \
    -exec sh -c 'gzip -9 -c "$1" > "$1.gz"' _ {} \;
else
  echo "    模型都在 COS，本机没有 models/，跳过"
fi
for f in "${SITE}"/*.json; do
  [ -f "$f" ] && gzip -9 -c "$f" > "$f.gz" || true
done
echo "    完成"

echo "==> 5/5 写 nginx 配置"
cat > /etc/nginx/sites-available/life-probe <<CONF
server {
    listen ${PORT};
    server_name ${DOMAIN};

    root ${SITE};
    index gallery.html;

    # 模型用预压好的 .gz，不动态压缩
    gzip_static on;
    gzip on;
    gzip_min_length 1024;
    # text/html 是 nginx 默认就带的，重复写会报 duplicate MIME type
    gzip_types application/json application/javascript text/css image/svg+xml;

    # 清单要即时生效，模型文件名带 id 可以长缓存
    location = /catalog.json {
        add_header Cache-Control "no-cache";
    }
    location /models/ {
        add_header Cache-Control "public, max-age=604800";
    }
    # 页面文件不缓存：改了灯光 / 底色，刷新即生效，免得浏览器拿旧 CSS/JS
    location ~* \.(?:css|js|html?)\$ {
        add_header Cache-Control "no-cache";
    }
    location / {
        try_files \$uri \$uri/ =404;
    }
}
CONF
ln -sf /etc/nginx/sites-available/life-probe /etc/nginx/sites-enabled/life-probe
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable --now nginx >/dev/null 2>&1 || true
systemctl reload nginx

echo
echo "==> 自检"
CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${PORT}/gallery.html" || echo 000)
echo "    gallery.html  ${CODE}"
if [ "$CODE" != "200" ]; then
  echo "    !! 本地都没通，看看 nginx 错误日志：tail -20 /var/log/nginx/error.log"
fi
curl -s "http://127.0.0.1:${PORT}/catalog.json" | head -c 200 || true
echo
echo
SUFFIX=""
[ "$PORT" != "80" ] && SUFFIX=":${PORT}"
echo "完成。接下来："
echo "  1. 控制台 → 防火墙/安全组 → 放通 ${PORT} 端口"
echo "  2. 浏览器打开 http://${DOMAIN/_/<公网IP>}${SUFFIX}/"
echo "  3. 换新标本时：本地 pack.sh --gallery → scp → 再跑一次本脚本"
echo
if [ -d /opt/life-probe ]; then
  echo "旧的生成端目录 /opt/life-probe 还在（含 work/ 里的中间产物和 .venv），不用了可以删："
  echo "  rm -rf /opt/life-probe"
  echo
fi
if [ "$PORT" != "80" ]; then
  echo "注：80 端口留给服务器上原有的服务了，图谱跑在 ${PORT}。"
  echo "    有域名后可以给图谱单独开 server 块，或者用 nginx 按域名分流共用 80/443。"
  echo
fi
echo "想上 HTTPS（推荐）："
echo "  apt-get install -y certbot python3-certbot-nginx"
echo "  certbot --nginx -d 你的域名"
