# 胎动记录 · Fetal Movement Tracker

给准爸妈用的轻量孕期记录系统：iPhone 快捷指令或网页按钮一键记录胎动、排便与宫缩，MySQL 存原始时间点，网页按**段涛医生的胎动计数口径**自动归并、分时段判断达标情况；宫缩页实时计时并按 5-1-1 规则提示。

没有 App，没有小程序，不依赖任何云服务。服务端是一个 Flask 小应用 + 一个 MySQL 表，用 Docker 一条命令跑起来。

> ⚠️ **免责声明**：本项目只是记录与统计工具，判定逻辑是段涛医生科普口径的工程化近似，**不能替代产检或医生诊断**。胎动异常请及时就医。

---

## 目录

- [它能做什么](#它能做什么)
- [段涛医生的胎动计数规则](#段涛医生的胎动计数规则)
- [本项目如何落地这些规则](#本项目如何落地这些规则)
- [页面展示](#页面展示)
- [整体架构](#整体架构)
- [快速开始](#快速开始)
- [配置项](#配置项)
- [API](#api)
- [iPhone 快捷指令配置](#iphone-快捷指令配置)
- [数据库表](#数据库表)
- [目录结构](#目录结构)
- [安全说明](#安全说明)

---

## 它能做什么

- **一键记录**：手机快捷指令发一个 GET 请求就记下当前时间，返回「本时段第 N 次 / 还差几次达标」。
- **汇总页「记胎动」按钮**：在汇总页点右下角粉色悬浮球「记胎动」，弹窗选「此刻动了一下」或「补记 N 分钟前」（含 1 / 3 / 5 / 10 分钟快捷按钮）；任何家人用手机浏览器打开就能记，不区分记录人；小米 / Android 手机不用装任何应用。
- **原始数据完整保留**：库里存的是每一次感觉到胎动的时间点，不丢原始信息，换算法也能重算。
- **自动归并**：相邻两次间隔 ≤5 分钟自动算作同一次胎动，能看出「哪几下其实是一串」。
- **三时段达标判断**：上午 / 下午 / 晚上各自独立计数，1 小时内满 3 次算达标；一天至少 1–2 个时段达标判为正常。
- **双页面查询**：汇总页看结论、时段、归并明细和 7 天趋势；原始数据页看每一下的精确时间和「动了多少下 / 多少分钟」。
- **按日期查看 + 月历**：两个页面都能选任意日期查看，页面之间互跳保持同一天；点日期栏弹出月历，每个日期格带三格显示上午 / 下午 / 晚上是否达标，选完留在当前页面
- **孕周展示（可选）**：设置预产期后，两个页面顶部按所选日期自动显示紧凑孕周（如「孕 28+3」，整周显示「孕 28」）；月历格子内也显示当天孕周（如「28+3」）。没设置预产期时页面不显示任何孕周，月历只按已有记录范围翻月
- **早中晚时间段可调**：在「设置」弹窗里分别设置上午 / 下午 / 晚上三个起始整点（默认 05:00 / 12:00 / 18:00），上午起点同时也是计数日起点；改后所有历史数据按新边界全局重算，原始记录不动
- **粉色主题 + 手动外观切换**：暖纸底 + 玫瑰墨色 + 系统衬线大数字，手机优先单列布局；「设置 → 外观」可切换跟随系统 / 浅色 / 深色（存本机，立即生效）
- **底部抽屉式弹层**：手机端的记胎动 / 设置 / 月历统一为底部抽屉，桌面端居中显示；支持 Esc 关闭、焦点归还与触控目标 ≥44px
- **排便记录子页面 `/bowel`**：孕妈排便记录（与胎动共用同一令牌与设计语言）。首页显示「上次排便」相对时间 + 绝对时间、今天次数、近 7 天次数；超 48 小时未排便时卡片变琥珀警示态；点「少 / 正常 / 多」三档按钮即按当前时间记一条（Toast 带 5 秒撤销）；最近 10 条可改时间 / 删除。只存「时间 + 量」，不记性状与记录人
- **宫缩记录子页面 `/contraction`**：宫缩来时点「宫缩开始」实时计时，结束时点「宫缩结束」存一条起止时间；首页看近 1 小时次数 / 平均间隔 / 平均持续，符合 **5-1-1**（近 60 分钟 ≥10 次、平均间隔 ≤5 分、平均持续 ≥60 秒）自动琥珀提示；历史按天分组、每次加载 3 天、可改开始/结束时间与删除；iPhone 快捷指令一个切换式 URL 即可开始/结束。只存「开始时间 + 结束时间」，不记强度与备注
- **底部三栏主导航**：胎动 / 宫缩 / 排便三页统一底部固定 tabbar（图标在上、文字在下，当前页玫瑰胶囊选中态），顶栏不再放跨页文字链；登录卡不显示底栏，胎动悬浮球与 Toast 浮在底栏之上

---

## 段涛医生的胎动计数规则

以下要点整理自段涛医生的科普表述，是整套统计逻辑的依据：

1. **一天数 3 次：上午、下午、晚上各一次。**
   不固定几点开始数——宝宝不会按作息时间表运动，可能今天上午动得多、明天下午动得多。所以是三个时段各数一次，不是每天固定时间打卡。

2. **不要固定时间数，等宝宝开始动了才开始数。**
   不是到点按秒表，而是先感觉到胎动，再从那一刻起算这一轮。

3. **一次胎动怎么算（核心）。**
   连续的一串动作——翻身、连踢、抖几下——**只要没有完全停下来，不管动多久、动多少下，都只算 1 次**；**完全停下来，隔 3–5 分钟之后再动，才算第二次胎动**。

4. **1 小时满 3 次通常就及格。**
   从任意一次胎动起算 1 小时，累计满 3 次就算达标；提前满 3 次可以停止，不必硬数满一小时。不满 3 次的话，从后面的胎动重新起算（滑动窗口），不要求卡在时段第一次胎动上。下午、晚上同理。

5. **一天怎样算正常。**
   一天上午、下午、晚上三个时段中，**至少有 1–2 个时段胎动明显且符合标准**，就属于正常胎动。

**关于「3–5 分钟」与「总时长」的易混点**：这里的间隔限制的是**相邻两次胎动之间的停顿**，不是一串胎动的总跨度。例如 17:44、17:45、17:47、17:50、17:51、17:55、17:56 这一串虽然跨了 12 分钟，但相邻最长停顿只有 4 分钟，没有「完全停下来满 5 分钟」，所以整串算 1 次。

---

## 本项目如何落地这些规则

规则里的模糊地带在工程上做了明确取值（都集中写在对应模块顶部常量里，方便调整）：

| 项 | 取值 | 说明 |
|---|---|---|
| 三时段 | 默认上午 `05:00–12:00`、下午 `12:00–18:00`、晚上 `18:00–次日 05:00` | 段医生未规定具体钟点，这里给出默认划分；三个起始整点可在页面「设置」里调整（`app_setting` 的 `slot_starts`，整点 0–23 且严格递增） |
| 计数日 | **从上午起点起算（默认 05:00）** | 起点之前的记录（默认凌晨 0–5 点）归入「前一天晚上」，避免熬夜记录被算到第二天 |
| 归并阈值 | **5 分钟**（`MERGE_GAP_SECONDS = 300`） | 相邻间隔 ≤5 分钟算同一串（偏保守，宁可合并）；可改为 180 秒切到 3 分钟口径 |
| 计数窗口 | 滑动窗口：从时段内**任意一串**起算 1 小时（`SESSION_LIMIT_MINUTES = 60`） | 窗口内累计到第 3 串即达标（取最早达标的窗口）；未达标时从后续串重新起算；达标后再动只计入次数 |
| 达标线 | **1 小时内满 3 次**（`PASS_COUNT = 3`） | 提前满 3 次仍按实际累计显示总次数 |
| 日结论 | 达标时段 ≥1 → **正常** | 0 个达标且当天未结束 → 观察中；历史某天 0 达标 → 未达标；无记录 → 未记录 |
| 动了多少分钟 | 每串 `max(1, ceil((最后一下 − 第一下) / 60 秒))` | 单下按 1 分钟计；例如 17:44–17:56 记 12 分钟 |

**归并是链式的**：只要相邻两次间隔 ≤5 分钟就并进同一串，串的总跨度不受限制；一串跨过时段边界时，整体归入**起点所在时段**。

**时段状态**：`达标` / `计数中`（最近一个计数窗口未结束且不足 3 次）/ `未满 3 次`（窗口已过仍未凑满）/ `等待开始` / `未到时间` / `未记录`。

---

## 页面展示

各页面共用一套登录方式：首次访问时输入令牌（或直接打开带 `?key=令牌` 的链接），之后靠 cookie 记住一年。胎动 / 宫缩 / 排便三页共用底部固定三栏导航（顺序：胎动 · 宫缩 · 排便；原始数据页归属胎动，登录卡不显示底栏）。

### 汇总页 `/`（也可访问 `/records`）

- 顶部日期导航：`‹ / 日期选择（点开月历）/ › / 回到今天`，可选任意日期查看
- 顶部日期条：大号衬线日期 + 「今天」标签，右侧为孕周徽章与日期导航（`‹ / 月历 / › / 回到今天`）；非今天才出现「回到今天」
- 设置抽屉：点击孕周徽章或右上角设置图标打开，可修改 / 清除预产期、调整早中晚三个起始整点（每行带实时范围预览，提供「恢复默认」；非法顺序由前端与服务端双重校验并提示），并可切换外观主题（跟随系统 / 浅色 / 深色）
- 月历抽屉：可翻月，每格显示日期数字 + 三色点（上午 / 下午 / 晚上：绿=达标、琥珀=未满 3 次、粉=计数中、灰=未记录）+ 孕周小字；今天为蓝框 + 右上蓝点，选中为粉框 + 浅粉底（选中就是今天时显示粉框 + 蓝点）；底部有文字说明与图例、「回到今天」。未来日期灰显不可点；设置预产期后只能翻到孕 0 周 0 天至孕 41 周之间的月份
- 右下角粉色悬浮球「记胎动」：固定悬浮在页面右侧，弹窗可选「此刻动了一下」或「补记 N 分钟前」（数字输入 + 1 / 3 / 5 / 10 分钟快捷按钮）；记录成功后弹窗直接显示接口返回的文案（如「已记录，本时段第 2 次（还差 1 次达标）」），关闭后刷新统计
- 今日结论（Hero）：衬线状态字（`正常 / 观察中 / 未达标 / 未记录`）+ 依据 + 三弧节律环（绿=达标、琥珀=未满、粉=计数中、灰=未记录/未到）+ 四项指标（有效胎动 / 原始记录 / 分钟 / 最近一次）
- 今日三段节律：上午 / 下午 / 晚上三张行卡，含范围、状态 pill、有效次数、三圆点进度、起数说明与时间串；当前时段带粉描边与「当前」标签
- 归并明细：时间轴式列表，按「每一次有效胎动」分组，多条合成的串可点开看原始时间点与备注，第 3 次达标标绿
- 近 7 天柱状图（截至所选日）：柱高为有效次数，柱下三色点显示三个时段状态，附文字图例
- 往期记录：紧凑卡片，显示日状态、汇总与三格时段迷你格，点击进入那一天
- 计数口径说明（可折叠）

### 原始数据页 `/records/raw`

- 顶部日期条与汇总页一致（月历选日期、孕周徽章、设置入口）；四张统计卡为「今天 / 所选日 下数与分钟数 + 累计 下数与分钟数」；每天一张卡片列出原始时间点、所属时段与备注
- 四张统计卡：所选日「动了多少下 / 多少分钟」+ 累计「动了多少下 / 多少分钟」
- 按日期列出全部原始记录：精确到秒、带「次日」标记和所属时段
- 选择日期后只显示那天的记录，可点「查看全部日期」回到全量列表

### 排便记录页 `/bowel`

- 由底部导航「排便」进入；顶栏只留品牌 + 孕周 chip（跟随预产期设置，只读）
- **上次排便卡**：相对时间（「3 小时 12 分钟前」）+ 绝对时间 + 量；状态 pill「节奏正常 / 已超过 48 小时 / 暂无记录」；超过 48 小时整卡变琥珀警示态并附提示条；底部两格指标「今天 N 次 / 近 7 天 M 次」
- **记一次**：少 / 正常 / 多三个并排按钮（三柱刻度表示量级），点一下立即按当前时间记录；Toast 带 5 秒「撤销」
- **近 7 天次数**：7 根柱条，今天用品牌粉渐变，0 次也显示
- **最近记录**：最近 10 条；铅笔按钮改时间（快捷补录：此刻 / 10·30 分钟前 / 1·2 小时前 / 昨天此刻，点一下即生效并可 5 秒撤销；「其他时间…」进入今天·昨天·前天 + 小时/分钟双列滚轮）、垃圾桶按钮经确认抽屉删除
- 未登录访问显示 401 登录卡（与 `/records` 同一令牌，`POST /bowel/login`）

### 宫缩记录页 `/contraction`

- 由底部导航「宫缩」进入；顶栏只留品牌 + 孕周 chip；未登录显示 401 登录卡（`POST /contraction/login`）
- **宫缩计时卡**：待开始显示「宫缩开始」主按钮 + 上次宫缩摘要；进行中显示呼吸光晕 + 衬线大号 `mm:ss` 实时计时（以服务端时间推算，不依赖手机时钟）+「宫缩结束」+「取消这次」；结束 Toast 5 秒「撤销」恢复进行中
- **近 1 小时**：三格指标（次数 / 平均间隔 / 平均持续），只统计已完成且开始时间落在最近 60 分钟内的宫缩；符合 5-1-1 时显示琥珀警示条，否则常驻浅色规则说明与免责声明
- **记录（按天分组）**：按有记录的自然日倒序，默认最近 3 天，底部「加载更早的记录」每次再加载 3 天；每行显示开始→结束、持续、间隔（首次 / 间隔较久 / 具体时长），铅笔改开始/结束时间（复用排便页「快捷补录 + 双列滚轮」，即时保存 + 5 秒撤销）、垃圾桶经确认抽屉删除

> 页面不显示 IP，但接口写入时会照常把来源 IP 存进数据库。

---

## 整体架构

```
iPhone 快捷指令
   │  GET /api/movement/add?key=...
   ▼
Flask + gunicorn（Docker 容器，端口 8899，IPv4/IPv6 双栈）
   │  PyMySQL
   ▼
MySQL 8.x（fetal_movement.movement_log）
   ▲
   │  同一服务渲染 HTML
浏览器 / 或 /records · /records/raw
   │  汇总页「记胎动」按钮：GET /api/movement/add[?minutes_ago=N]
```

- 无状态服务：所有统计都是每次请求时从全量原始记录实时计算，改算法不用迁移数据。
- 双栈监听：gunicorn 绑定 `[::]:8899`，系统 `bindv6only=0` 时同时接受 IPv4 与 IPv6。
- 时间统一按 `+08:00` 本地时间处理，写入与读取都按无时区 `DATETIME` 存本地时间。

---

## 快速开始

### 1. 准备 MySQL 与表结构

任意 MySQL 8.0+（本项目用 8.4 LTS 验证）。执行建库建表脚本：

```bash
mysql -uroot -p < sql/init.sql
```

### 2. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env，至少改掉 API_KEY 和 DB_PASSWORD
# 生成随机令牌示例：
# openssl rand -hex 24
```

### 3. 用 Docker 运行

```bash
docker build -t fetal-api:1.0 .

docker run -d --name fetal-api --restart unless-stopped \
  --network host --env-file .env \
  fetal-api:1.0
```

> 用 `--network host` 是为了让容器直接访问宿主机 `127.0.0.1:3306` 的 MySQL，并直接监听 8899。
> 如果 MySQL 也在 Docker 里且不想用 host 网络，可改 `DB_HOST` 为宿主机局域网 IP 并映射 `-p 8899:8899`（注意 `--bind [::]` 与端口映射对 IPv6 的影响）。

检查：

```bash
curl http://127.0.0.1:8899/health
# {"db":"up","ok":true}
```

### 4. 本地直接运行（不用 Docker）

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export $(grep -v '^#' .env | xargs)   # 或手动 export 各变量
gunicorn --workers 2 --threads 4 --bind "[::]:8899" app:app
```

---

## 配置项

全部通过环境变量传入，`.env` 不要提交到版本库：

| 变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `API_KEY` | 是 | — | 接口与页面访问令牌，建议 48 位随机十六进制 |
| `DB_PASSWORD` | 是 | — | MySQL 密码 |
| `DB_HOST` | 否 | `127.0.0.1` | MySQL 地址 |
| `DB_PORT` | 否 | `3306` | MySQL 端口 |
| `DB_USER` | 否 | `root` | MySQL 用户 |
| `DB_NAME` | 否 | `fetal_movement` | 数据库名 |

统计口径参数在 `fetal_api/movement.py` 顶部：`MERGE_GAP_SECONDS`、`SESSION_LIMIT_MINUTES`、`PASS_COUNT`；时段与预产期默认值在 `fetal_api/settings.py` 顶部。

---

## API

鉴权：请求头 `X-Api-Key: <令牌>`，或查询参数 `?key=<令牌>`；已登录页面的 `HttpOnly` cookie `fk` 也可调用（供汇总页「记胎动」按钮同源请求）。`/health` 与页面路径除外。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/health` | 健康检查，返回 `{"ok":true,"db":"up"}` |
| `GET` | `/api/movement/add` | **快捷入口**。记录一次胎动，可带 `at=`（时间）、`minutes_ago=`（几分钟前，0–1440，与 `at` 同时给时以 `at` 为准）、`note=`（备注） |
| `POST` | `/api/movement` | JSON 或表单提交 `{moved_at, note, minutes_ago}` 新增记录 |
| `GET` | `/api/movement/today` | 今日（计数日）统计：有效次数、原始条数、分钟数、三时段状态 |
| `GET` | `/api/movement/recent?n=10` | 最近 N 条原始记录（含 IP） |
| `GET` | `/api/movement/calendar?month=YYYY-MM` | 月历数据：该月每日三时段状态（三格）、当天孕周（`gest`，未设置预产期时为 `null`）、是否可选，以及 `min_month` / `max_month` 翻月范围 |
| `GET` | `/api/settings` | 读取应用设置：预产期 `due_date`、时段起始整点 `slot_hours`（`{am, pm, ev}`）与范围文案 `slot_ranges` |
| `POST` | `/api/settings` | JSON 或表单提交；`due_date`（空字符串清除）、`slot_am` / `slot_pm` / `slot_ev`（0–23 整点，需满足 上午 < 下午 < 晚上，否则 400）。可只传其中一组；同时传时先全部校验再一起保存 |
| `GET` | `/`、`/records` | 汇总页（`?date=YYYY-MM-DD` 按日期查看） |
| `GET` | `/records/raw` | 原始数据页（`?date=YYYY-MM-DD` 按日期筛选） |
| `GET` | `/bowel` | 排便记录页（同一令牌，`fk` cookie / `?key=`；未登录返回 401 登录卡） |
| `POST` | `/bowel/login` | 排便页登录表单（字段 `key`），成功后写 `fk` cookie 并跳转 `/bowel` |
| `GET` | `/api/bowel/summary` | 排便首页数据：`now`、`warn_hours`（48）、`last`、`is_warn`、`hours_since_last`、`today_count`、`week_total`、`week`（近 7 天每天次数）、`recent`（最近 10 条） |
| `POST` | `/api/bowel` | 新增排便记录：`amount` 必填 `small/medium/large`；`recorded_at` 可选（`YYYY-MM-DDTHH:MM` 或 `YYYY-MM-DD HH:MM[:SS]`），缺省为当前时间，晚于现在返回 400。返回 `id`、`record`、`message` 与最新 `summary` |
| `PATCH` | `/api/bowel/<id>` | 修改某条记录的时间：`recorded_at` 必填且不得晚于现在；不存在返回 404。返回最新 `summary` |
| `DELETE` | `/api/bowel/<id>` | 删除某条记录；不存在返回 404。返回最新 `summary` |
| `GET` | `/contraction` | 宫缩记录页（同一令牌，`fk` cookie / `?key=`；未登录返回 401 登录卡） |
| `POST` | `/contraction/login` | 宫缩页登录表单（字段 `key`），成功后写 `fk` cookie 并跳转 `/contraction` |
| `GET` | `/api/contraction/summary` | 宫缩首页数据：`now`、`ongoing`、`last_completed`、`recent_1h{count,avg_interval_sec,avg_duration_sec,meets_511}`、`days`（最近 3 个有记录的天）、`has_more` |
| `GET` | `/api/contraction/history?before=YYYY-MM-DD` | 分页加载更早：返回 `before` 之前最近 3 个有记录的天及记录、`has_more` |
| `GET` / `POST` | `/api/contraction/start` | 开始一次宫缩（服务端当前时间）；已有进行中 → 409 `ok:false,error`（不覆盖），返回 `message` 与最新 `summary` |
| `GET` / `POST` | `/api/contraction/end` | 结束当前进行中宫缩；无进行中 → 409；返回 `record_id`、`message` 与最新 `summary` |
| `GET` / `POST` | `/api/contraction/toggle` | **快捷指令推荐**：有进行中→结束，否则→开始；永远 200，返回 `action`（`start`/`end`）、`record_id`、`message`（可直接用于通知）与最新 `summary` |
| `PATCH` | `/api/contraction/<id>` | 改 `started_at` / `ended_at`（分钟或秒粒度均可）；`ended_at: null` = 撤销结束恢复进行中（需无其他进行中）。校验：开始 ≤ 现在、结束 > 开始、结束 ≤ 现在；返回最新 `summary` |
| `DELETE` | `/api/contraction/<id>` | 删除某条（含进行中）；返回最新 `summary` |

记录对象：`{id, started_at, ended_at, duration_sec, interval_sec}`（时间为 `YYYY-MM-DD HH:MM:SS` 字符串，`ended_at` / 持续为 `null` 表示进行中；间隔 = 本次开始 − 上一条已完成宫缩的开始，全库首条为 `null`）。

### 记录示例

```bash
# 一键记录此刻（最常用）
curl "http://HOST:8899/api/movement/add?key=$API_KEY"

# 补录时间 + 中文备注（URL 需编码，curl -G --data-urlencode 会自动处理）
curl -G "http://HOST:8899/api/movement/add" \
  --data-urlencode "key=$API_KEY" \
  --data-urlencode "at=2026-12-14 17:34:00" \
  --data-urlencode "note=左侧踢动"

# 补记 5 分钟前（相对当前时间倒推，范围 0–1440 分钟）
curl "http://HOST:8899/api/movement/add?key=$API_KEY&minutes_ago=5"

# JSON 新增
curl -X POST "http://HOST:8899/api/movement?key=$API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"moved_at":"2026-12-14 20:06:00","note":"连续打嗝"}'
```

`/api/movement/add` 返回示例（`message` 可直接在快捷指令通知里显示）：

```json
{
  "ok": true,
  "id": 12,
  "moved_at": "2026-12-14 19:47:00",
  "note": null,
  "ip": "203.0.113.10",
  "today_count": 12,
  "slot": "晚上",
  "slot_count": 3,
  "message": "已记录，本时段第 3 次，已达标"
}
```

连续动作（与上次间隔 ≤5 分钟）会返回：「已记录，与上次连续，仍算本时段第 N 次（还差 X 次达标）」。
未填 `at` 且未填 `minutes_ago` 时取数据库 `NOW()`（容器/MySQL 时区需为 `+08:00`）。`minutes_ago` 必须是 `0–1440` 的整数，否则返回 400。

---

## iPhone 快捷指令配置

1. 打开「快捷指令」→ 新建，添加操作 **「获取 URL 的内容」**
2. URL 填：`http://你的域名或IP:8899/api/movement/add?key=你的令牌`
3. 方法保持 `GET`
4. 添加 **「获取字典值」**，键填 `message`（输入选上一步的输出）
5. 添加 **「显示通知」**，内容选上一步的字典值
6. 命名「记胎动」，添加到主屏幕，或到「设置 → 辅助功能 → 触控 → 轻点背面」绑成双击
7. 首次运行会弹「是否允许访问本地网络」，必须允许

之后每次点一下就会记下当前时间，并弹出「已记录，本时段第 2 次（还差 1 次达标）」之类的提示，快捷指令本身不需要随口径调整。

### 宫缩快捷指令（一个按钮开始 / 结束）

同样用「获取 URL 的内容」+「获取字典值 `message`」+「显示通知」三步，URL 填：

```
https://你的域名/api/contraction/toggle?key=你的令牌
```

- 无进行中 → 开始，通知「宫缩开始 21:40:12」
- 有进行中 → 结束，通知「宫缩结束：持续 52 秒 · 间隔 6 分 12 秒」
- 想拆成两个按钮时分别用 `/api/contraction/start` 与 `/api/contraction/end`（重复开始 / 无进行中结束返回 409 + 可读 `error`）
- 重复点开始不会覆盖已有计时；网页端与快捷指令共用同一个进行中状态

### 小米 / Android：直接用汇总页的「记胎动」按钮

不需要安装任何应用。手机浏览器打开 `http://你的域名或IP:8899/`（或 `/records`）（首次输入令牌，或打开带 `?key=令牌` 的链接种 cookie），之后：

1. 点右下角粉色悬浮球 **「记胎动」** 弹出窗口
2. 选 **「此刻动了一下」** 立即记录当前时间；或选 **「N 分钟前」**（输入 1–1440 分钟，或点 1 / 3 / 5 / 10 分钟快捷按钮）补记
3. 弹窗直接显示结果文案（如「已记录，本时段第 2 次（还差 1 次达标）」），点「好了，刷新查看」后统计刷新

- 不区分记录人，谁方便谁记都一样；5 分钟内的重复点击会自动归入同一串，有效次数不会多算
- 把 `/`（或 `/records`）添加到手机浏览器桌面，下次点图标打开即可
- 打开 `/#record` 或 `/records#record` 会在页面加载后自动弹出「记胎动」窗口

**网络提示**：
- 局域网内直接把地址写成 `http://<主机局域网IP>:8899/...`。
- 外网访问需要公网 IPv6（或隧道/反代），配合 DDNS 跟随前缀变化；域名只有 AAAA 记录时，手机所在网络也要支持 IPv6。
- 给主机做静态 IP 绑定，避免 DHCP 换了地址导致快捷指令失效。

---

## 数据库表

`sql/init.sql` 包含完整建库建表语句，共四张表：`movement_log`（胎动原始记录）、`app_setting`（应用设置，键值对，存 `due_date` 预产期和 `slot_starts` 时段起始整点 JSON）、`bowel_records`（孕妈排便记录，只存 `recorded_at` 时间与 `amount` 量 `small/medium/large`）和 `contraction_records`（宫缩记录，只存 `started_at` 与 `ended_at`，`ended_at` 为 `NULL` 表示进行中）。

> 已有库升级：重新执行 `sql/init.sql` 即可（`CREATE TABLE IF NOT EXISTS` 不会动已有数据），或只执行其中新增的一段。

```sql
CREATE TABLE `movement_log` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `moved_at` datetime NOT NULL COMMENT '胎动发生时间（本地时间 +08:00）',
  `note` varchar(255) DEFAULT NULL COMMENT '备注：如 左侧踢动 / 连续打嗝 / 力度强',
  `ip` varchar(45) DEFAULT NULL COMMENT '来源 IP',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '记录写入时间',
  PRIMARY KEY (`id`),
  KEY `idx_moved_at` (`moved_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='胎动时间记录表';
```

- `ip` 字段可空：接口写入时自动记录来源地址（IPv4/IPv6，去掉 `::ffff:` 前缀；仅回环来源才信任 `X-Forwarded-For`）。
- 历史数据若在加字段前写入，`ip` 为空属正常。

```sql
CREATE TABLE `app_setting` (
  `k` varchar(64) NOT NULL COMMENT '设置键，如 due_date',
  `v` varchar(255) NOT NULL COMMENT '设置值，如 2027-03-06 或 {"am":5,"pm":12,"ev":18}',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`k`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='应用设置表（如预产期）';
```

孕周换算：`孕 0 周 0 天 = 预产期 − 280 天`，`孕 40 周 0 天 = 预产期当天`，预产期后继续按 `孕 40+N` 算；设置预产期后月历可选 / 可翻范围是 `预产期 − 280 天` 到 `min(今天, 预产期 + 7 天 即孕 41 周 0 天)`。

```sql
CREATE TABLE `contraction_records` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `started_at` datetime NOT NULL COMMENT '宫缩开始时间（本地时间 +08:00）',
  `ended_at` datetime DEFAULT NULL COMMENT '宫缩结束时间；NULL 表示正在进行、尚未点结束',
  PRIMARY KEY (`id`),
  KEY `idx_contraction_started_at` (`started_at`),
  KEY `idx_contraction_open` (`ended_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='宫缩记录表（只存开始/结束时间）';
```

5-1-1 判定常量写在 `fetal_api/contraction.py` 顶部：`CONTRACTION_INTERVAL_SEC=300`、`CONTRACTION_DURATION_SEC=60`、`CONTRACTION_COUNT=10`，需要微调只改一处。

---

## 目录结构

```
fetal-api/
├── app.py                  # Flask 应用入口：注册蓝图、全局鉴权、/health
├── fetal_api/              # 业务包
│   ├── __init__.py         # 包说明
│   ├── config.py           # 环境变量（数据库、API_KEY）与 TZ / 星期常量
│   ├── db.py               # MySQL 连接工具（get_conn）
│   ├── auth.py             # 全局 API Key 鉴权、登录 cookie
│   ├── settings.py         # 应用设置、早中晚时段、预产期/孕周与通用请求工具
│   ├── movement.py         # 胎动记录：段涛口径统计、胎动 API、汇总/原始数据页路由
│   ├── bowel.py            # 排便记录：bowel_records 读写、API 与 /bowel 页面路由
│   └── contraction.py      # 宫缩记录：5-1-1 统计、API 与 /contraction 页面路由
├── templates/
│   ├── index.html         # 汇总页 + 登录页模板（含页面专属样式与记胎动脚本）
│   ├── raw.html            # 原始数据页模板
│   ├── bowel.html          # 排便记录页模板（含页面专属样式与记录/改时间/删除/撤销脚本）
│   ├── contraction.html    # 宫缩记录页模板（计时、近 1 小时、5-1-1、按天分组历史、改时间/删除）
│   ├── _tabbar.html        # 三页共用：底部三栏主导航（按 active_tab 高亮）
│   ├── _tokens.css         # 各页共用：设计令牌（浅/深色）与基础组件样式
│   ├── _widgets.css        # 两页共用：设置抽屉 / 月历抽屉样式
│   └── _widgets.html       # 两页共用：设置抽屉（预产期 + 时段 + 外观）+ 月历抽屉 + 主题/弹层/Toast 脚本
├── sql/
│   └── init.sql            # 建库建表脚本
├── Dockerfile              # python:3.12-slim + gunicorn 双栈
├── requirements.txt        # Python 依赖
├── .env.example            # 环境变量样例（不含真实密钥）
├── .dockerignore
├── .gitignore
└── README.md
```

---

## 安全说明

- 所有写接口与页面都需要令牌；无令牌返回 401。页面首次登录后写 `HttpOnly` cookie；已登录的 `fk` cookie 也可调用写接口（供汇总页「记胎动」按钮同源请求）。
- **生产环境建议上 HTTPS**：明文 HTTP 下令牌会以明文经过网络。可配合域名 + Let's Encrypt（DNS-01 验证）或 Cloudflare Tunnel / 反向代理。
- 不要把 `.env`、数据库密码、真实令牌、个人域名和 IP 提交到仓库；`.gitignore` 已忽略 `.env*`（`.env.example` 除外）。
- 若直接暴露到公网，建议给接口加访问频率限制，并定期备份 MySQL 数据。
