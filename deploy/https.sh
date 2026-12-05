#!/usr/bin/env bash
# 给图谱站配「域名 + 443」（在服务器上执行，需要 root）：
#
#   scp deploy/https.sh root@<公网IP>:/tmp/
#   ssh root@<公网IP> 'bash /tmp/https.sh probe.example.com'
#
# 前提：域名的 A 记录已经指到这台机器的公网 IP。Let's Encrypt 是从公网回连校验的，
#      解析没生效就一定失败，别急着怀疑脚本。
#
# 做的事：
#   1. 查解析、把站点配置的 server_name 改成域名；
#   2. 看 80 端口在谁手里：
#        空闲 / nginx 自己持有 → HTTP-01，certbot 全自动签 + 配跳转；
#        被别的进程占着        → DNS-01，按提示在 DNSPod 加一条 TXT 再回车；
#   3. 证书就绪后给同一个 server 块补 listen 443 ssl http2（location 规则只留一份），reload；
#   4. 自检 https，并打印后续动作。
#
# 合规提醒（境内服务器）：域名解析到中国大陆机房的 80 / 443 必须先办 ICP 备案，
# 没备案会被拦。不想备案就走 Cloudflare 代理（见文末），或把站点放境外（deploy/pages.sh）。
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${EMAIL:-}"
SITE="${SITE:-/var/www/life-probe}"
CONF="/etc/nginx/sites-available/life-probe"
PORT="${PORT:-}"

if [ -z "$DOMAIN" ]; then
  echo "用法：bash deploy/https.sh <域名>          # 例：probe.example.com"
  echo "      EMAIL=me@example.com bash ...      # 顺便登记证书到期提醒"
  exit 1
fi
if [ "$(id -u)" != "0" ]; then
  echo "需要 root：sudo bash $0 $DOMAIN"
  exit 1
fi
if [ ! -f "$CONF" ]; then
  echo "没找到 ${CONF}：先用 deploy/static.sh 把站点部署好，再来配域名"
  exit 1
fi

LISTENERS() {
  if command -v ss >/dev/null 2>&1; then
    ss -lntp 2>/dev/null | grep -E ":$1[[:space:]]" || true
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null || true
  fi
}

# 端口从现有配置里读，别写死 8080
[ -n "$PORT" ] || PORT=$(sed -n 's/.*listen \([0-9]\+\).*/\1/p' "$CONF" | head -1)
PORT="${PORT:-80}"

echo "==> 1/5 解析检查"
IP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)
RESOLVED=$(getent hosts "$DOMAIN" 2>/dev/null | awk '{print $1; exit}' || true)
echo "    本机公网 IP： ${IP:-未知}"
echo "    ${DOMAIN} → ${RESOLVED:-未解析}"
if [ -n "$IP" ] && [ -n "$RESOLVED" ] && [ "$IP" != "$RESOLVED" ]; then
  echo "    !! 解析和本机 IP 不一致。"
  echo "       前面有 CDN / 反代（Cloudflare 橙云等）时这是正常的，证书只能走 DNS 验证；"
  echo "       没有 CDN 就先去 DNSPod 加 A 记录，dig +short ${DOMAIN} 出本机 IP 再跑。"
fi

echo "==> 2/5 改 server_name 并 reload"
sed -i "s/^[[:space:]]*server_name .*/    server_name ${DOMAIN};/" "$CONF"
nginx -t
systemctl reload nginx
echo "    ${CONF} → server_name ${DOMAIN}（站点仍在 :${PORT} 可访问，IP 直连不断）"

CERT="/etc/letsencrypt/live/${DOMAIN}"
echo "==> 3/5 证书"
if [ -f "${CERT}/fullchain.pem" ]; then
  echo "    已有证书，跳过申请（续期交给 certbot.timer）"
else
  if ! command -v certbot >/dev/null 2>&1; then
    apt-get update -y
    apt-get install -y certbot python3-certbot-nginx
  fi
  echo "    提醒：HTTP-01 是 Let's Encrypt 从公网回连 80 校验，安全组要临时放通 80"
  HOLD80=$(LISTENERS 80)
  if [ -z "$HOLD80" ] || echo "$HOLD80" | grep -q nginx; then
    echo "    80 端口可用（空闲或 nginx 自己持有），走 HTTP-01 自动签"
    ARGS=(-d "$DOMAIN" --nginx --non-interactive --agree-tos)
    if [ -n "$EMAIL" ]; then ARGS+=(-m "$EMAIL"); else ARGS+=(--register-unsafely-without-email); fi
    certbot "${ARGS[@]}" --redirect
  else
    echo "    80 端口被别的进程占着，不碰它："
    echo "$HOLD80" | sed 's/^/      /'
    echo "    改用 DNS-01：下面会给出 TXT 记录名和值，去 DNSPod 加上后回车继续"
    ARGS=(certonly -d "$DOMAIN" --manual --preferred-challenges dns --agree-tos)
    if [ -n "$EMAIL" ]; then ARGS+=(-m "$EMAIL"); else ARGS+=(--register-unsafely-without-email); fi
    certbot "${ARGS[@]}"
    echo "    手动 DNS 证书 90 天有效，到期前再跑一次本脚本（脚本会认已有证书，不会重复签）"
  fi
fi

echo "==> 4/5 补 443 监听（同一 server 块多挂一个端口，location 规则不重复）"
# certbot 自己写的是 listen 443 ssl;，顺手补 http2
sed -i 's/^\([[:space:]]*listen 443 ssl\)\(\s*;\)/\1 http2\2/' "$CONF"
if grep -q "listen 443" "$CONF"; then
  echo "    certbot 已经写好了，跳过"
else
  awk -v cert="$CERT" -v port="$PORT" '
    { print }
    !done && $0 ~ ("^[[:space:]]*listen[[:space:]]+" port ";") {
      print "    listen 443 ssl http2;";
      print "    ssl_certificate     " cert "/fullchain.pem;";
      print "    ssl_certificate_key " cert "/privkey.pem;";
      print "    ssl_protocols TLSv1.2 TLSv1.3;";
      print "    add_header Strict-Transport-Security \"max-age=31536000\" always;";
      done = 1
    }
  ' "$CONF" > "${CONF}.new"
  mv "${CONF}.new" "$CONF"
fi

nginx -t
systemctl reload nginx

echo "==> 5/5 自检"
CODE=$(curl -sk -o /dev/null -w '%{http_code}' -H "Host: ${DOMAIN}" "https://127.0.0.1/gallery.html" || echo 000)
CERT_SUBJECT=$(openssl x509 -in "${CERT}/fullchain.pem" -noout -subject 2>/dev/null || echo '')
echo "    本机 https/gallery.html → ${CODE}"
echo "    ${CERT_SUBJECT}"
if [ "$CODE" != "200" ]; then
  echo "    !! 本机都没通，看日志：tail -20 /var/log/nginx/error.log"
fi

echo
echo "完成。接下来（顺序别反）："
echo "  1. 控制台 → 防火墙/安全组 → 放通 443（8080 先留着，两条路都通再关）"
echo "  2. 浏览器打开 https://${DOMAIN}/"
echo "  3. 生成端改入口：把 js/agent.js 的 GALLERY_URL 换成 https://${DOMAIN}/"
echo "     macOS：sed -i '' \"s|export const GALLERY_URL = .*|export const GALLERY_URL = 'https://${DOMAIN}/';|\" js/agent.js"
echo "  4. 续期演练：certbot renew --dry-run"
echo
HOLD80=$(LISTENERS 80)
if [ -n "$HOLD80" ] && ! echo "$HOLD80" | grep -q nginx; then
  echo "注：80 被别的服务占着，所以没做 http→https 跳转，用户必须直接输 https://${DOMAIN}/。"
  echo
fi
echo "境内机房没做 ICP 备案的话，80 / 443 会被拦（和证书无关，是备案墙）。三条出路："
echo "  A. 正常备案：腾讯云 → 备案 → 域名 + 主体资料，约 1–3 周；备案下来后本脚本重跑一遍即可。"
echo "  B. 免备案快路：域名 DNS 托管到 Cloudflare，橙云开启，"
echo "     源站端口保持 ${PORT}（Cloudflare 支持回源到 8080），SSL 模式选 Full，对外就是 https://${DOMAIN}/。"
echo "  C. 干脆不放境内：bash deploy/pages.sh → 拖到 Cloudflare Pages，自带 https://xxx.pages.dev，零备案。"
echo
echo "以后重跑 deploy/static.sh 不会丢 443：脚本会认 /etc/letsencrypt/live/${DOMAIN}/ 自动补回来。"
