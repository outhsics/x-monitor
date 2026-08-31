#!/bin/bash
# 每日任务:确保监控站在线,并触发一次抓取
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:$PATH
if ! /usr/bin/curl -s --max-time 3 http://127.0.0.1:8787/api/status > /dev/null; then
  cd "$(dirname "$0")"
  nohup /usr/bin/python3 server.py >> server.log 2>&1 &
  sleep 2
fi
/usr/bin/curl -s --max-time 300 -X POST http://127.0.0.1:8787/api/refresh
