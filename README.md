# X 清单监控站 · AI Builders Monitor

每天自动抓取一批 X(Twitter)账号的最新推文,做价值排序后在本地网页浏览。纯 Python 标准库实现(零第三方依赖),数据存 SQLite,适合放在家里的小主机/NAS/VPS 上长期跑。

![status](https://img.shields.io/badge/python-3.9%2B-blue) ![deps](https://img.shields.io/badge/dependencies-0-green)

## 功能

- **每日抓取**:定时(或手动)抓取监控名单的最新推文,存入 SQLite
- **价值排序**:互动热度(赞/转/评,对数)+ 内容量 + 原创加分,算出 0~10 价值分;默认过滤转推和低互动短帖
- **多种浏览**:时间范围筛选(今天/3天/7天/30天/全部)、搜索、按作者筛选、最新/最热/价值排序、按日期分组
- **名单管理**:网页上开关某人的每日抓取、随时手动刷新单人
- **额度可见**:页头实时显示本月 API 用量,接近上限自动停抓

## 快速开始

```bash
git clone https://github.com/outhsics/x-monitor.git
cd x-monitor
cp .env.example .env          # 填入你的 RapidAPI Key
python3 server.py             # 打开 http://127.0.0.1:8787
```

- 数据源:[twitter-api45 @ RapidAPI](https://rapidapi.com/alexanderxbx/api/twitter-api45)(免费档 $0/月,1000 次请求)
- 首次运行后,在网页「📋 监控名单」里把你想跟踪的人打开开关,点「刷新」做首次抓取
- 额度:每日定时刷新只拉时间线(1 次/人/天),手动刷新单人才更新资料(2 次)。跟踪 30 人 ≈ 900 次/月,免费额度内

## 定时抓取

任意 cron(每天一次):

```cron
0 9 * * * curl -s -X POST http://127.0.0.1:8787/api/refresh
```

或用仓库里的 `daily.sh`(会顺带把服务拉起来)。

## 部署

### macOS launchd(开机自启)

```bash
cat > ~/Library/LaunchAgents/com.user.x-monitor.plist   # 见仓库示例
launchctl load ~/Library/LaunchAgents/com.user.x-monitor.plist
```

### Docker(任意 VPS)

```bash
docker build -t x-monitor .
docker run -d --name x-monitor -p 8787:8787 --env-file .env -v $PWD/data:/app/data x-monitor
```

### 注意

- 服务默认只监听 `127.0.0.1`(仅本机);如需局域网访问,改 `server.py` 里的 bind 地址并自行加访问控制
- API Key 走 `.env` / 环境变量,不要提交到仓库

## 目录结构

```
server.py    # 后端:HTTP 服务 + SQLite + twitter-api45 客户端
index.html   # 前端单页(原生 JS)
daily.sh     # 每日任务:确保在线 + 触发抓取
data.db      # SQLite 数据(运行后生成,已 gitignore)
```
