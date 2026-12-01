#!/usr/bin/env bash
# GitHub Actions 的 SSH 入口，部署在服务器 /opt/agri/run-deploy.sh。
# authorized_keys 里把这把公钥限制为只能执行本脚本。
#
# 注意：这里不要提前 git pull。deploy.sh 内部会先用 flock 串行化，
# 再执行 git pull -> compose pull -> up -d -> 健康检查。
# 前后端两个仓库会同时触发部署，提前 pull 会并发抢同一个 git ref。
set -euo pipefail
exec bash /opt/agri/agri_backend/deploy/deploy.sh
