#!/bin/zsh
# 双击运行：起工作流桥接服务（静态页面 + 技能流水线）并打开浏览器
cd "$(dirname "$0")"
PORT=8848
MODE=${LIFE_MODE:-live}     # 默认真实生成；LIFE_MODE=replay 才用回放演示

# 端口被占了就换一个
while lsof -i :$PORT >/dev/null 2>&1; do
  PORT=$((PORT + 1))
done

# 本地凭证文件（不要提交到仓库）
if [ -f .env.local ]; then
  source .env.local
fi

# COS_SECRET_ID / COS_SECRET_KEY 是同一套腾讯云密钥，缺 TENCENTCLOUD_* 时会被自动沿用
if [ -n "$TENCENTCLOUD_SECRET_ID" ] || [ -n "$COS_SECRET_ID" ]; then
  echo "生成凭证：已提供 → 每次拍照都真实调用混元 3D"
else
  echo "生成凭证：未提供 → 无法真实生成"
  echo "  在 .env.local 里写："
  echo "  export TENCENTCLOUD_SECRET_ID=你的SecretId"
  echo "  export TENCENTCLOUD_SECRET_KEY=你的SecretKey"
  echo "  export TENCENTCLOUD_REGION=ap-guangzhou   # 按开通地域填"
  echo "  只想演示界面：LIFE_MODE=replay ./start.command"
fi

echo "生成端：http://127.0.0.1:$PORT/"
echo "图谱端：http://127.0.0.1:$PORT/gallery.html"

python3 tools/bridge.py --port $PORT --host 127.0.0.1 --mode $MODE --open
