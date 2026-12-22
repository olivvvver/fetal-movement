"""
胎动记录 HTTP API
用于接收 iPhone 快捷指令发来的胎动时间并写入 MySQL (fetal_movement.movement_log)

认证：请求头 X-Api-Key，或 ?key= 查询参数
页面：/ 或 /records 汇总页（段涛口径统计），/records/raw 原始数据页（首次需输入令牌，之后走 cookie）
"""
import os
import json
import math
import datetime
from flask import (
    Flask, request, jsonify, redirect, make_response, render_template,
)
import pymysql
from dateutil import parser as dtparser

app = Flask(__name__)

DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_USER = os.environ.get("DB_USER", "root")
DB_PASS = os.environ["DB_PASSWORD"]
DB_NAME = os.environ.get("DB_NAME", "fetal_movement")
API_KEY = os.environ["API_KEY"]

TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 段涛口径参数
MERGE_GAP_SECONDS = 300         # 相邻两次间隔 <=5 分钟算同一串（同一次）
SESSION_LIMIT_MINUTES = 60      # 每个时段从第一次胎动起算 1 小时
PASS_COUNT = 3                  # 1 小时内满 3 次达标

# 早中晚时段设置：三个起始整点可调；上午起点同时是计数日起点（此前记录归前一天晚上）
SLOT_STARTS_KEY = "slot_starts"
SLOT_KEYS = ("am", "pm", "ev")
SLOT_NAMES = {"am": "上午", "pm": "下午", "ev": "晚上"}
DEFAULT_SLOT_HOURS = {"am": 5, "pm": 12, "ev": 18}

OPEN_PATHS = {
    "/", "/health", "/records", "/records/login", "/records/raw",
    "/bowel", "/bowel/login", "/contraction", "/contraction/login",
}


def get_conn():
    return pymysql.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASS,
        database=DB_NAME, charset="utf8mb4", autocommit=True,
        cursorclass=pymysql.cursors.DictCursor,
    )


# ---------------------------------------------------------------------------
# 应用设置与孕周（app_setting 表；目前只存预产期 due_date）
# ---------------------------------------------------------------------------

DUE_KEY = "due_date"
PREGNANCY_DAYS = 280            # 孕 0 周 0 天 = 预产期 - 280 天；预产期当天 = 孕 40 周 0 天
MAX_GEST_DAYS = 41 * 7          # 月历可选上限：孕 41 周 0 天 = 预产期 + 7 天


def get_setting(key):
    """读取单个应用设置；不存在返回 None。"""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT v FROM app_setting WHERE k = %s", (key,))
            row = cur.fetchone()
        return row["v"] if row else None
    finally:
        conn.close()


def save_setting(key, value):
    """写入单个应用设置；value 为 None 表示删除。"""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            if value is None:
                cur.execute("DELETE FROM app_setting WHERE k = %s", (key,))
            else:
                cur.execute(
                    "INSERT INTO app_setting (k, v) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE v = VALUES(v)",
                    (key, value),
                )
    finally:
        conn.close()


def default_slot_hours():
    """默认时段起点：上午 05 / 下午 12 / 晚上 18（段涛口径默认划分）。"""
    return dict(DEFAULT_SLOT_HOURS)


def valid_slot_hours(d):
    """校验三个值为 0–23 整数且 上午 < 下午 < 晚上；合法返回新 dict，否则 None。"""
    if not isinstance(d, dict):
        return None
    vals = {}
    for k in SLOT_KEYS:
        v = d.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 23:
            return None
        vals[k] = v
    if not (vals["am"] < vals["pm"] < vals["ev"]):
        return None
    return vals


def parse_slot_hours(raw):
    """解析设置里保存的时段 JSON；缺省或非法返回 None。"""
    if not raw:
        return None
    try:
        return valid_slot_hours(json.loads(raw))
    except (TypeError, ValueError):
        return None


def get_slot_hours():
    """读取时段设置；未设置或异常时回退默认值 05 / 12 / 18。"""
    return parse_slot_hours(get_setting(SLOT_STARTS_KEY)) or default_slot_hours()


def parse_hour_value(raw):
    """解析表单/接口里的整点小时（0–23）；非法返回 None。"""
    if isinstance(raw, bool) or raw is None:
        return None
    s = str(raw).strip()
    if not s.isdigit():
        return None
    n = int(s)
    return n if 0 <= n <= 23 else None


def make_slot_defs(hours):
    """按时段设置生成 (key, 名称, 范围文案) 列表。"""
    am, pm, ev = hours["am"], hours["pm"], hours["ev"]
    return (
        ("am", "上午", f"{am:02d}–{pm:02d}"),
        ("pm", "下午", f"{pm:02d}–{ev:02d}"),
        ("ev", "晚上", f"{ev:02d}–{am:02d}"),
    )


def slot_view(hours):
    """模板用的时段展示上下文：时点数、范围文案、计数日起点。"""
    return {
        "slot_hours": dict(hours),
        "slot_ranges": {k: r for k, _, r in make_slot_defs(hours)},
        "day_start_hhmm": f"{hours['am']:02d}:00",
    }


def parse_iso_date(raw):
    """解析 YYYY-MM-DD；空值或非法返回 None。"""
    try:
        return datetime.datetime.strptime(str(raw).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def get_due_date():
    """读取已设置的预产期；未设置或格式不对返回 None。"""
    return parse_iso_date(get_setting(DUE_KEY) or "")


def gestation(d, due):
    """按预产期推算某一天的孕周；未设置预产期或该日早于孕 0 周 0 天返回 None。"""
    if due is None or d is None:
        return None
    total = PREGNANCY_DAYS - (due - d).days
    if total < 0:
        return None
    weeks, days = divmod(total, 7)
    return {
        "weeks": weeks,
        "days": days,
        "cell_text": f"{weeks}+{days}",                                  # 月历格子：28+3 / 28+0
        "chip_text": f"孕 {weeks}+{days}" if days else f"孕 {weeks}",    # 顶部徽章：孕 28+3 / 孕 28
    }


def calendar_bounds(today_d, first_record_d, due):
    """月历可选日期范围（含两端）。

    已设置预产期：孕 0 周 0 天（预产期 - 280 天）～ min(今天, 孕 41 周 0 天即预产期 + 7 天)；
    未设置预产期：最早记录日 ～ 今天（未来日期始终不可选）。
    """
    if due is not None:
        lo = due - datetime.timedelta(days=PREGNANCY_DAYS)
        hi = min(today_d, due + datetime.timedelta(days=MAX_GEST_DAYS - PREGNANCY_DAYS))
    else:
        lo = first_record_d
        hi = today_d
    return lo, hi


def get_client_ip():
    """取客户端真实 IP；本机回环且有 XFF 时优先采用，最后去掉 v4-mapped 前缀。"""
    ip = (request.remote_addr or "").strip()
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd and ip in ("127.0.0.1", "::1"):
        ip = fwd.split(",")[0].strip()
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    return ip or None


def unauthorized():
    return jsonify(ok=False, error="unauthorized: 缺少或错误的 X-Api-Key"), 401


@app.before_request
def _auth():
    if request.path in OPEN_PATHS:
        return None
    key = (
        request.headers.get("X-Api-Key")
        or request.args.get("key")
        or request.cookies.get("fk")
    )
    if not API_KEY or key != API_KEY:
        return unauthorized()
    return None


def parse_at(raw):
    """把各种格式的时间字符串转成 naive datetime（+08:00 本地时间）。"""
    if raw is None or str(raw).strip() == "":
        return None
    dt = dtparser.parse(str(raw).strip())
    if dt.tzinfo is not None:
        dt = dt.astimezone(TZ_CN).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------------------
# 段涛口径统计
# ---------------------------------------------------------------------------

def now_cn():
    return datetime.datetime.now(TZ_CN).replace(tzinfo=None)


def count_date(dt, hours):
    """计数日：从上午起点算起，起点之前的记录归前一天晚上。"""
    return (dt - datetime.timedelta(hours=hours["am"])).date()


def slot_key(dt, hours):
    """按设置的三个起点判断 dt 所属时段（相对上午起点取模 24 小时后落在哪一段）。"""
    am, pm, ev = hours["am"], hours["pm"], hours["ev"]
    rel_min = ((dt.hour * 60 + dt.minute) - am * 60) % 1440
    if rel_min < (pm - am) * 60:
        return "am"
    if rel_min < (ev - am) * 60:
        return "pm"
    return "ev"


def slot_bounds(day, hours):
    """某天三个时段的起止时间；晚上跨午夜到次日 am 起点。"""
    base = datetime.datetime.combine(day, datetime.time(0, 0))
    am, pm, ev = hours["am"], hours["pm"], hours["ev"]
    t = datetime.timedelta
    return {
        "am": (base + t(hours=am), base + t(hours=pm)),
        "pm": (base + t(hours=pm), base + t(hours=ev)),
        "ev": (base + t(hours=ev), base + t(hours=24 + am)),
    }


def merge_clusters(rows, hours):
    """按时间排序的原始记录 -> 归并后的有效胎动串。

    相邻两条间隔 >5 分钟开启新的一串；跨时段的连续动作整体归入起点所在时段。
    """
    clusters = []
    for r in rows:
        if clusters and (r["moved_at"] - clusters[-1]["last"]).total_seconds() <= MERGE_GAP_SECONDS:
            c = clusters[-1]
            c["last"] = r["moved_at"]
            c["items"].append(r)
        else:
            clusters.append({
                "start": r["moved_at"], "last": r["moved_at"], "items": [r],
            })
    for c in clusters:
        c["day"] = count_date(c["start"], hours)
        c["slot"] = slot_key(c["start"], hours)
        c["n"] = len(c["items"])
        # 这一串动了多少分钟：第一下到最后一下，向上取整，单独一下算 1 分钟
        span = (c["last"] - c["start"]).total_seconds()
        c["minutes"] = max(1, int(math.ceil(span / 60.0)))
    return clusters


def cluster_time_label(c):
    prefix = "次日 " if c["start"].date() != c["day"] else ""
    s = c["start"].strftime("%H:%M")
    e = c["last"].strftime("%H:%M")
    return prefix + (s if s == e else f"{s}–{e}")


def find_qual_window(cl):
    """滑动窗口：找出最早的达标窗口。

    从时段内任意一串起算 SESSION_LIMIT_MINUTES 分钟，窗口内累计满
    PASS_COUNT 串即达标；取最早满足条件的起算串，对应「提前满 3 次即可停止」。
    返回 (qual_index, qual_at, win_start, win_end, win_count)；未达标返回 None。
    """
    n = len(cl)
    if n < PASS_COUNT:
        return None
    span = datetime.timedelta(minutes=SESSION_LIMIT_MINUTES)
    for i in range(n - PASS_COUNT + 1):
        win_start = cl[i]["start"]
        win_end = win_start + span
        q = i + PASS_COUNT - 1          # 窗口内第 PASS_COUNT 串，即达成达标的那一次
        if cl[q]["start"] <= win_end:
            win_count = sum(1 for c in cl[i:] if c["start"] <= win_end)
            return q, cl[q]["start"], win_start, win_end, win_count
    return None


def last_window(cl):
    """未达标时，包含最后一串的最长计数窗口（起点最早的 1 小时窗）。

    返回 (win_start, win_end, win_count)。
    """
    span = datetime.timedelta(minutes=SESSION_LIMIT_MINUTES)
    j = len(cl) - 1
    last = cl[-1]["start"]
    while j > 0 and last - cl[j - 1]["start"] <= span:
        j -= 1
    win_start = cl[j]["start"]
    return win_start, win_start + span, len(cl) - j


def build_slot(day, key, name, rng, cl, bounds, now):
    slot_start, slot_end = bounds
    count = len(cl)
    raw = sum(c["n"] for c in cl)
    minutes = sum(c["minutes"] for c in cl)
    qual = find_qual_window(cl)
    qual_index = qual_at = None
    need = None
    if qual is not None:
        qual_index, qual_at, win_start, win_end, win_count = qual
    elif count:
        win_start, win_end, win_count = last_window(cl)
    else:
        win_start = win_end = win_count = None

    if count:
        if qual is not None:
            status, label = "ok", "达标"
            sub = f"{win_start:%H:%M} 起数 · 第 {PASS_COUNT} 次在 {qual_at:%H:%M}"
        elif now < win_end:
            status, label = "counting", "计数中"
            need = max(1, PASS_COUNT - win_count)
            remain = max(1, int(math.ceil((win_end - now).total_seconds() / 60.0)))
            sub = f"{win_start:%H:%M} 起数 · 还差 {need} 次 · 剩 {remain} 分钟"
        else:
            status, label = "fail", "未满 3 次"
            sub = f"{win_start:%H:%M} 起 1 小时内 {win_count} 次，窗口已过"
    else:
        if now < slot_start:
            status, label, sub = "future", "未到时间", "还没到时间"
        elif now < slot_end:
            status, label, sub = "waiting", "等待开始", "等宝宝动了开始数"
        else:
            status, label, sub = "none", "未记录", "没有记录"

    return {
        "key": key, "name": name, "range": rng,
        "clusters": cl, "count": count, "raw": raw, "minutes": minutes,
        "status": status, "status_label": label, "sub": sub,
        "qual_index": qual_index, "qual_at": qual_at, "need": need,
        "win_start": win_start, "win_end": win_end, "win_count": win_count,
        "chips": [{"label": cluster_time_label(c), "n": c["n"]} for c in cl],
    }


def cluster_view(c, slot, index):
    minute_set = {it["moved_at"].strftime("%H:%M") for it in c["items"]}
    use_seconds = len(minute_set) < len(c["items"])
    items = []
    for it in c["items"]:
        prefix = "次日 " if it["moved_at"].date() != c["day"] else ""
        fmt = "%H:%M:%S" if use_seconds else "%H:%M"
        items.append({
            "time": prefix + it["moved_at"].strftime(fmt),
            "note": it["note"] or "",
        })
    return {
        "slot_name": slot["name"],
        "index": index,
        "label": cluster_time_label(c),
        "n": c["n"],
        "minutes": c["minutes"],
        "is_qual": slot["qual_index"] is not None and (index - 1) == slot["qual_index"],
        "items": items,
    }


def build_day(day, day_clusters, now, hours):
    bounds = slot_bounds(day, hours)
    slot_list = []
    for key, name, rng in make_slot_defs(hours):
        cl = day_clusters.get(key, [])
        slot_list.append(build_slot(day, key, name, rng, cl, bounds[key], now))
    slots = {s["key"]: s for s in slot_list}

    raw = sum(s["raw"] for s in slot_list)
    eff = sum(s["count"] for s in slot_list)
    minutes = sum(s["minutes"] for s in slot_list)
    ok_slots = [s for s in slot_list if s["status"] == "ok"]
    day_end = bounds["ev"][1]

    if ok_slots:
        status, label = "normal", "正常"
        desc = f"已有 {len(ok_slots)} 个时段达标（标准：至少 1–2 个时段）"
    elif now < day_end:
        if raw == 0:
            status, label = "empty", "未记录"
            desc = "今天还没有记录，宝宝动了就点快捷指令"
        else:
            status, label = "watching", "观察中"
            desc = "还没有达标时段，今天还在继续数"
    else:
        if raw == 0:
            status, label, desc = "none", "未记录", "这天没有记录"
        else:
            status, label = "fail", "未达标"
            desc = "0 个时段达标，建议留意，必要时咨询医生"

    groups = []
    for s in slot_list:
        for i, c in enumerate(s["clusters"], start=1):
            groups.append(cluster_view(c, s, i))

    last_at = None
    for s in slot_list:
        for c in s["clusters"]:
            if last_at is None or c["last"] > last_at:
                last_at = c["last"]

    return {
        "date": day,
        "date_iso": day.strftime("%Y-%m-%d"),
        "label": f"{day.month}月{day.day}日",
        "weekday": WEEKDAYS[day.weekday()],
        "status": status,
        "status_label": label,
        "status_desc": desc,
        "raw": raw,
        "effective": eff,
        "minutes": minutes,
        "slots": slots,
        "slot_list": slot_list,
        "groups": groups,
        "qual_slots": len(ok_slots),
        "last_at": last_at,
    }


def analyze(rows, now=None, hours=None):
    """rows 必须按 moved_at, id 升序。返回全量统计结构。"""
    now = now or now_cn()
    hours = hours or get_slot_hours()
    today_d = count_date(now, hours)
    clusters = merge_clusters(rows, hours)

    day_clusters = {}
    for c in clusters:
        day_clusters.setdefault(c["day"], {}).setdefault(c["slot"], []).append(c)

    days = {}
    for d in set(day_clusters.keys()) | {today_d}:
        days[d] = build_day(d, day_clusters.get(d, {}), now, hours)

    return {
        "now": now,
        "today_date": today_d,
        "clusters": clusters,
        "day_clusters": day_clusters,
        "days": days,
        "total_raw": len(rows),
        "total_minutes": sum(c["minutes"] for c in clusters),
    }


def fetch_rows(conn=None):
    close = False
    if conn is None:
        conn = get_conn()
        close = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, moved_at, note FROM movement_log "
                "ORDER BY moved_at ASC, id ASC"
            )
            return cur.fetchall()
    finally:
        if close:
            conn.close()


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def insert_record(moved_at_raw, note, minutes_ago_raw=None):
    minutes_ago = None
    if minutes_ago_raw is not None and str(minutes_ago_raw).strip() != "":
        try:
            minutes_ago = int(str(minutes_ago_raw).strip())
        except ValueError:
            return jsonify(ok=False, error="minutes_ago 必须是整数（分钟）"), 400
        if minutes_ago < 0 or minutes_ago > 1440:
            return jsonify(ok=False, error="minutes_ago 范围 0–1440"), 400

    try:
        dt = parse_at(moved_at_raw)
    except (ValueError, OverflowError) as e:
        return jsonify(ok=False, error=f"时间格式无法解析: {moved_at_raw} ({e})"), 400

    # 相对补记：优先采用显式 at；否则按 minutes_ago 从当前时间倒推
    if dt is None and minutes_ago is not None:
        dt = now_cn().replace(microsecond=0) - datetime.timedelta(minutes=minutes_ago)

    if note is not None:
        note = str(note).strip() or None
        if note and len(note) > 255:
            note = note[:255]

    ip = get_client_ip()
    hours = get_slot_hours()

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            if dt is None:
                cur.execute(
                    "INSERT INTO movement_log (moved_at, note, ip) "
                    "VALUES (NOW(), %s, %s)",
                    (note, ip),
                )
            else:
                cur.execute(
                    "INSERT INTO movement_log (moved_at, note, ip) "
                    "VALUES (%s, %s, %s)",
                    (dt, note, ip),
                )
            new_id = cur.lastrowid
            cur.execute("SELECT moved_at FROM movement_log WHERE id = %s", (new_id,))
            moved_at = cur.fetchone()["moved_at"]

        rows = fetch_rows(conn)
        an = analyze(rows, hours=hours)

        # 定位刚插入的这条属于哪一串、本时段第几次
        target = None
        for c in an["clusters"]:
            for pos, it in enumerate(c["items"]):
                if it["id"] == new_id:
                    target = (c, pos)
                    break
            if target:
                break

        day_obj = an["days"].get(count_date(moved_at, hours))
        if target is None or day_obj is None:
            return jsonify(
                ok=True, id=new_id, moved_at=moved_at.strftime("%Y-%m-%d %H:%M:%S"),
                note=note, ip=ip, today_count=0,
                message="已记录",
            )

        c, pos_in_cluster = target
        slot = day_obj["slots"][c["slot"]]
        idx = slot["clusters"].index(c) + 1

        if slot["status"] == "ok":
            if (idx - 1) == slot["qual_index"]:
                suffix = "，已达标"
            else:
                suffix = "，本时段已达标"
        elif slot["status"] == "counting":
            suffix = f"（还差 {slot['need']} 次达标）"
        else:
            suffix = "（1 小时计数窗口已过）"

        if pos_in_cluster > 0:
            cont = "与上次连续，仍算本时段"
        else:
            cont = "本时段"
        message = f"已记录，{cont}第 {idx} 次{suffix}"

        return jsonify(
            ok=True,
            id=new_id,
            moved_at=moved_at.strftime("%Y-%m-%d %H:%M:%S"),
            note=note,
            ip=ip,
            today_count=day_obj["raw"],
            slot=slot["name"],
            slot_count=idx,
            message=message,
        )
    finally:
        conn.close()


@app.get("/health")
def health():
    try:
        conn = get_conn()
        conn.close()
        return jsonify(ok=True, db="up")
    except Exception as e:
        return jsonify(ok=False, db="down", error=str(e)), 500


@app.post("/api/movement")
def add_post():
    data = request.get_json(silent=True) or {}
    moved_at = data.get("moved_at") or data.get("at")
    note = data.get("note")
    minutes_ago = data.get("minutes_ago")
    if moved_at is None and request.form:
        moved_at = request.form.get("moved_at") or request.form.get("at")
        note = note if note is not None else request.form.get("note")
        if minutes_ago is None:
            minutes_ago = request.form.get("minutes_ago")
    return insert_record(moved_at, note, minutes_ago)


@app.get("/api/movement/add")
def add_get():
    """最省事的写法：快捷指令一个 GET 就能记录，时间默认当前时刻。"""
    return insert_record(
        request.args.get("at"), request.args.get("note"),
        request.args.get("minutes_ago"),
    )


@app.get("/api/movement/today")
def today():
    conn = get_conn()
    try:
        rows = fetch_rows(conn)
    finally:
        conn.close()
    an = analyze(rows)
    day = an["days"][an["today_date"]]
    slots = [
        {
            "slot": s["name"], "status": s["status"], "count": s["count"],
            "raw": s["raw"], "sub": s["sub"],
        }
        for s in day["slot_list"]
    ]
    last_at = day["last_at"].strftime("%H:%M:%S") if day["last_at"] else None
    return jsonify(
        ok=True,
        date=day["date"].strftime("%Y-%m-%d"),
        today_count=day["raw"],
        effective_count=day["effective"],
        minutes=day["minutes"],
        day_status=day["status"],
        day_status_label=day["status_label"],
        slots=slots,
        last_at=last_at,
        message=f"今天原始 {day['raw']} 下，有效胎动 {day['effective']} 次（{day['status_label']}）",
    )


@app.get("/api/movement/recent")
def recent():
    try:
        n = max(1, min(int(request.args.get("n", 10)), 100))
    except ValueError:
        n = 10
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, moved_at, note, ip, created_at FROM movement_log "
                "ORDER BY moved_at DESC, id DESC LIMIT %s",
                (n,),
            )
            rows = cur.fetchall()
        for r in rows:
            r["moved_at"] = r["moved_at"].strftime("%Y-%m-%d %H:%M:%S")
            r["created_at"] = r["created_at"].strftime("%Y-%m-%d %H:%M:%S")
        return jsonify(ok=True, count=len(rows), items=rows)
    finally:
        conn.close()


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    """读取 / 保存应用设置：预产期 due_date + 早中晚三个起始整点（slot_am / slot_pm / slot_ev）。"""
    if request.method == "GET":
        due = get_due_date()
        hours = get_slot_hours()
        return jsonify(
            ok=True,
            due_date=due.strftime("%Y-%m-%d") if due else None,
            slot_hours=hours,
            slot_ranges={k: r for k, _, r in make_slot_defs(hours)},
        )

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form

    has_due = "due_date" in data
    has_slots = any(k in data for k in ("slot_am", "slot_pm", "slot_ev"))
    if not has_due and not has_slots:
        return jsonify(ok=False, error="没有可保存的设置项"), 400

    # 先全部校验，再一起落库，避免只保存一半
    due_action = None
    if has_due:
        raw = str(data.get("due_date") or "").strip()
        if raw == "":
            due_action = "clear"
        else:
            d = parse_iso_date(raw)
            if d is None:
                return jsonify(ok=False, error="预产期格式应为 YYYY-MM-DD"), 400
            due_action = d

    slot_values = None
    if has_slots:
        am = parse_hour_value(data.get("slot_am"))
        pm = parse_hour_value(data.get("slot_pm"))
        ev = parse_hour_value(data.get("slot_ev"))
        if am is None or pm is None or ev is None:
            return jsonify(ok=False, error="时段必须是 0–23 的整点（如 5 表示 05:00）"), 400
        if am >= pm:
            return jsonify(ok=False, error="下午开始时间必须晚于上午开始时间"), 400
        if pm >= ev:
            return jsonify(ok=False, error="晚上开始时间必须晚于下午开始时间"), 400
        slot_values = {"am": am, "pm": pm, "ev": ev}

    if due_action == "clear":
        save_setting(DUE_KEY, None)
    elif due_action is not None:
        save_setting(DUE_KEY, due_action.strftime("%Y-%m-%d"))
    if slot_values is not None:
        save_setting(SLOT_STARTS_KEY, json.dumps(slot_values))

    hours = slot_values or get_slot_hours()
    due = get_due_date()
    gest = gestation(count_date(now_cn(), hours), due)
    if slot_values is not None and due_action is not None:
        msg = "已保存预产期和时间段"
    elif slot_values is not None:
        msg = "已保存时间段"
    elif due_action == "clear":
        msg = "已清除预产期"
    else:
        msg = "已保存预产期"
    return jsonify(
        ok=True,
        due_date=due.strftime("%Y-%m-%d") if due else None,
        gest_today=gest["chip_text"] if gest else None,
        slot_hours=hours,
        slot_ranges={k: r for k, _, r in make_slot_defs(hours)},
        message=msg,
    )


@app.get("/api/movement/calendar")
def api_calendar():
    """月历数据：某月每日三时段达标状态（三格）+ 孕周 + 可选/可翻月范围。"""
    now = now_cn()
    hours = get_slot_hours()
    today_d = count_date(now, hours)
    try:
        view = datetime.datetime.strptime(
            (request.args.get("month") or "").strip(), "%Y-%m"
        ).date().replace(day=1)
    except ValueError:
        view = today_d.replace(day=1)

    rows = fetch_rows()
    an = analyze(rows, now, hours)
    due = get_due_date()
    first_d = min([an["clusters"][0]["day"]] + [today_d]) if an["clusters"] else today_d
    lo, hi = calendar_bounds(today_d, first_d, due)
    min_month = lo.replace(day=1)
    max_month = hi.replace(day=1)
    if view < min_month:
        view = min_month
    if view > max_month:
        view = max_month

    if view.month == 12:
        next_m = view.replace(year=view.year + 1, month=1)
    else:
        next_m = view.replace(month=view.month + 1)

    days = []
    d = view
    while d < next_m:
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now, hours)
        gest = gestation(d, due)
        days.append({
            "date": d.strftime("%Y-%m-%d"),
            "day": d.day,
            "cells": [_cell_state(day["slots"][k]["status"]) for k in ("am", "pm", "ev")],
            "gest": gest["cell_text"] if gest else None,
            "selectable": lo <= d <= hi,
            "is_today": d == today_d,
        })
        d += datetime.timedelta(days=1)

    return jsonify(
        ok=True,
        month=view.strftime("%Y-%m"),
        title=f"{view.year}年{view.month}月",
        first_weekday=view.weekday(),  # 0 = 周一
        days=days,
        today=today_d.strftime("%Y-%m-%d"),
        min_month=min_month.strftime("%Y-%m"),
        max_month=max_month.strftime("%Y-%m"),
        due_date=due.strftime("%Y-%m-%d") if due else None,
    )


# ---------------------------------------------------------------------------
# 排便记录（bowel_records 表；孕期个人记录，只存时间 + 量）
# ---------------------------------------------------------------------------

BOWEL_WARN_HOURS = 48                    # 超过该小时数未排便 => 首页警示态
BOWEL_AMOUNTS = ("small", "medium", "large")
BOWEL_AMOUNT_LABELS = {"small": "少", "medium": "正常", "large": "多"}
BOWEL_RECENT_LIMIT = 10                  # 最近记录列表条数


def parse_bowel_at(raw):
    """解析排便时间：YYYY-MM-DDTHH:MM / YYYY-MM-DD HH:MM[:SS] / 带时区 ISO8601。

    返回去掉微秒的本地 naive datetime（Asia/Shanghai）；空值或非法返回 None。
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(TZ_CN).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def bowel_record_dict(row):
    """bowel_records 行 -> 页面/接口用字典（时间格式化为本地字符串并带中文量标签）。"""
    return {
        "id": row["id"],
        "recorded_at": row["recorded_at"].strftime("%Y-%m-%d %H:%M:%S"),
        "amount": row["amount"],
        "amount_label": BOWEL_AMOUNT_LABELS.get(row["amount"], row["amount"]),
    }


def bowel_summary(now=None):
    """排便首页所需的全部数据：上次记录、今天次数、近 7 天每天次数、最近 10 条。"""
    now = now or now_cn()
    today = now.date()
    tomorrow = today + datetime.timedelta(days=1)
    week_start = today - datetime.timedelta(days=6)
    today_lo = datetime.datetime.combine(today, datetime.time.min)
    tomorrow_lo = datetime.datetime.combine(tomorrow, datetime.time.min)
    week_lo = datetime.datetime.combine(week_start, datetime.time.min)

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, recorded_at, amount FROM bowel_records "
                "ORDER BY recorded_at DESC, id DESC LIMIT %s",
                (BOWEL_RECENT_LIMIT,),
            )
            recent_rows = cur.fetchall()
            cur.execute(
                "SELECT COUNT(*) AS n FROM bowel_records "
                "WHERE recorded_at >= %s AND recorded_at < %s",
                (today_lo, tomorrow_lo),
            )
            today_count = int(cur.fetchone()["n"])
            cur.execute(
                "SELECT recorded_at, amount FROM bowel_records "
                "WHERE recorded_at >= %s AND recorded_at < %s",
                (week_lo, tomorrow_lo),
            )
            week_rows = cur.fetchall()
    finally:
        conn.close()

    counts_by_date = {}
    for r in week_rows:
        d = r["recorded_at"].date()
        counts_by_date[d] = counts_by_date.get(d, 0) + 1

    week = []
    for i in range(6, -1, -1):
        d = today - datetime.timedelta(days=i)
        week.append({
            "date": d.isoformat(),
            "weekday": WEEKDAYS[d.weekday()],
            "count": counts_by_date.get(d, 0),
            "is_today": d == today,
        })

    recent = [bowel_record_dict(r) for r in recent_rows]
    last = recent_rows[0] if recent_rows else None
    hours_since_last = None
    if last is not None:
        hours_since_last = round((now - last["recorded_at"]).total_seconds() / 3600.0, 2)

    return {
        "ok": True,
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "warn_hours": BOWEL_WARN_HOURS,
        "today_date": today.isoformat(),
        "today_count": today_count,
        "week_total": sum(w["count"] for w in week),
        "last": recent[0] if recent else None,
        "hours_since_last": hours_since_last,
        "is_warn": bool(last is not None and (now - last["recorded_at"]).total_seconds() > BOWEL_WARN_HOURS * 3600),
        "week": week,
        "recent": recent,
    }


def _payload():
    """读取写接口参数：JSON 优先，其次表单。"""
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return request.form.to_dict()
    return {}


@app.get("/api/bowel/summary")
def api_bowel_summary():
    try:
        return jsonify(bowel_summary())
    except Exception as e:
        return jsonify(ok=False, error=f"读取排便记录失败：{e}"), 500


@app.post("/api/bowel")
def api_bowel_add():
    """新增一条排便记录：amount 必填 small/medium/large；recorded_at 缺省为当前时间，不得晚于现在。"""
    data = _payload()
    amount = str(data.get("amount") or "").strip()
    if amount not in BOWEL_AMOUNTS:
        return jsonify(ok=False, error="amount 必须是 small / medium / large"), 400
    now = now_cn()
    raw = data.get("recorded_at")
    if raw is not None and str(raw).strip() != "":
        at = parse_bowel_at(raw)
        if at is None:
            return jsonify(ok=False, error="recorded_at 时间格式无法解析"), 400
        if at > now:
            return jsonify(ok=False, error="时间不能晚于现在"), 400
    else:
        at = now.replace(microsecond=0)

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO bowel_records (recorded_at, amount) VALUES (%s, %s)",
                (at, amount),
            )
            new_id = cur.lastrowid
    finally:
        conn.close()

    summary = bowel_summary()
    record = next((r for r in summary["recent"] if r["id"] == new_id), None)
    return jsonify(
        ok=True,
        id=new_id,
        record=record,
        message=f"已记录：{BOWEL_AMOUNT_LABELS[amount]} · {at.strftime('%H:%M')}",
        summary=summary,
    )


@app.route("/api/bowel/<int:rid>", methods=["PATCH", "DELETE"])
def api_bowel_item(rid):
    """修改某条记录的时间（PATCH）或删除某条记录（DELETE）。"""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM bowel_records WHERE id = %s", (rid,))
            if not cur.fetchone():
                return jsonify(ok=False, error="记录不存在"), 404
            if request.method == "DELETE":
                cur.execute("DELETE FROM bowel_records WHERE id = %s", (rid,))
            else:
                data = _payload()
                at = parse_bowel_at(data.get("recorded_at"))
                if at is None:
                    return jsonify(ok=False, error="recorded_at 必填，格式为 YYYY-MM-DDTHH:MM"), 400
                if at > now_cn():
                    return jsonify(ok=False, error="时间不能晚于现在"), 400
                cur.execute(
                    "UPDATE bowel_records SET recorded_at = %s WHERE id = %s",
                    (at, rid),
                )
    finally:
        conn.close()
    return jsonify(ok=True, id=rid, summary=bowel_summary())


# ---------------------------------------------------------------------------
# 宫缩记录（contraction_records 表；只存开始/结束时间，5-1-1 工程近似）
# ---------------------------------------------------------------------------

CONTRACTION_INTERVAL_SEC = 300      # 5-1-1：平均间隔 ≤ 5 分钟
CONTRACTION_DURATION_SEC = 60       # 5-1-1：平均持续 ≥ 60 秒
CONTRACTION_COUNT = 10              # 5-1-1：近 1 小时 ≥ 10 次
CONTRACTION_HISTORY_DAYS = 3        # 历史分页每次加载 3 个有记录的自然日
CONTRACTION_LONG_GAP_SEC = 21600    # 间隔 > 6 小时视为「间隔较久」（前端展示用）


def fmt_duration_cn(sec):
    """秒数 -> 中文可读时长：58 秒 / 1 分 10 秒 / 1 小时 5 分 / 1 天 3 小时。"""
    if sec is None:
        return "—"
    sec = int(round(sec))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        m, r = divmod(sec, 60)
        return f"{m} 分 {r} 秒" if r else f"{m} 分"
    if sec < 86400 * 2:
        h, r = divmod(sec, 3600)
        m = r // 60
        return f"{h} 小时 {m} 分" if m else f"{h} 小时"
    d, r = divmod(sec, 86400)
    h = r // 3600
    return f"{d} 天 {h} 小时" if h else f"{d} 天"


def parse_contraction_at(raw):
    """解析宫缩时间字符串；返回本地 naive datetime（秒精度）；空值或非法返回 None。"""
    return parse_bowel_at(raw)


def contraction_record_dict(row, interval_sec=None):
    """contraction_records 行 -> 页面/接口用字典。"""
    return {
        "id": row["id"],
        "started_at": row["started_at"].strftime("%Y-%m-%d %H:%M:%S"),
        "ended_at": row["ended_at"].strftime("%Y-%m-%d %H:%M:%S") if row["ended_at"] else None,
        "duration_sec": (
            int((row["ended_at"] - row["started_at"]).total_seconds())
            if row["ended_at"] else None
        ),
        "interval_sec": interval_sec,
    }


def _contraction_day_groups(enriched, now, before=None, limit=CONTRACTION_HISTORY_DAYS):
    """已完成记录（升序、带 interval_sec）-> 按有记录的自然日倒序分组，每次 limit 天。"""
    groups = {}
    for r in enriched:
        d = r["started_at"].date()
        if before is not None and d >= before:
            continue
        groups.setdefault(d, []).append(r)
    day_keys = sorted(groups.keys(), reverse=True)
    has_more = len(day_keys) > limit
    today = now.date()
    days = []
    for d in day_keys[:limit]:
        off = (today - d).days
        if off == 0:
            label, sub = "今天", f"{d.month} 月 {d.day} 日 · {WEEKDAYS[d.weekday()]}"
        elif off == 1:
            label, sub = "昨天", f"{d.month} 月 {d.day} 日 · {WEEKDAYS[d.weekday()]}"
        elif off == 2:
            label, sub = "前天", f"{d.month} 月 {d.day} 日 · {WEEKDAYS[d.weekday()]}"
        else:
            label, sub = f"{d.month} 月 {d.day} 日", WEEKDAYS[d.weekday()]
        days.append({
            "date": d.isoformat(),
            "label": label,
            "sub": sub,
            "count": len(groups[d]),
            "records": [contraction_record_dict(x, x["interval_sec"]) for x in reversed(groups[d])],
        })
    return days, has_more


def contraction_summary(now=None, before=None, limit=CONTRACTION_HISTORY_DAYS):
    """宫缩首页数据：进行中、上次已完成、近 1 小时统计与 5-1-1、按天分组历史。"""
    now = now or now_cn()
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, started_at, ended_at FROM contraction_records "
                "ORDER BY started_at ASC, id ASC"
            )
            rows = cur.fetchall()
    finally:
        conn.close()

    ongoing_row = next((r for r in rows if r["ended_at"] is None), None)
    completed = [r for r in rows if r["ended_at"] is not None]

    prev_start = None
    enriched = []
    for r in completed:
        interval_sec = (
            int((r["started_at"] - prev_start).total_seconds()) if prev_start else None
        )
        enriched.append({**r, "interval_sec": interval_sec})
        prev_start = r["started_at"]

    window_start = now - datetime.timedelta(hours=1)
    win = [r for r in enriched if r["started_at"] >= window_start]
    n = len(win)
    avg_dur = (
        round(sum((r["ended_at"] - r["started_at"]).total_seconds() for r in win) / n)
        if n else None
    )
    avg_int = (
        round((win[-1]["started_at"] - win[0]["started_at"]).total_seconds() / (n - 1))
        if n >= 2 else None
    )
    meets = (
        n >= CONTRACTION_COUNT
        and avg_int is not None and avg_int <= CONTRACTION_INTERVAL_SEC
        and avg_dur is not None and avg_dur >= CONTRACTION_DURATION_SEC
    )

    days, has_more = _contraction_day_groups(enriched, now, before=before, limit=limit)
    return {
        "ok": True,
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "ongoing": contraction_record_dict(ongoing_row) if ongoing_row else None,
        "last_completed": contraction_record_dict(enriched[-1], enriched[-1]["interval_sec"]) if enriched else None,
        "recent_1h": {
            "count": n,
            "avg_interval_sec": avg_int,
            "avg_duration_sec": avg_dur,
            "meets_511": meets,
        },
        "days": days,
        "has_more": has_more,
    }


def _contraction_start():
    """开始一次宫缩；已有进行中返回 409 提示，不覆盖。"""
    now = now_cn().replace(microsecond=0)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, started_at FROM contraction_records "
                "WHERE ended_at IS NULL ORDER BY started_at ASC, id ASC LIMIT 1"
            )
            row = cur.fetchone()
            if row:
                return False, f"已有进行中的宫缩（开始于 {row['started_at']:%H:%M}），请先结束", None, "start"
            cur.execute("INSERT INTO contraction_records (started_at) VALUES (%s)", (now,))
            rid = cur.lastrowid
    finally:
        conn.close()
    return True, f"宫缩开始 {now:%H:%M:%S}", rid, "start"


def _contraction_end():
    """结束当前进行中宫缩；无进行中返回 409。"""
    now = now_cn().replace(microsecond=0)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, started_at FROM contraction_records "
                "WHERE ended_at IS NULL ORDER BY started_at ASC, id ASC LIMIT 1"
            )
            row = cur.fetchone()
            if not row:
                return False, "当前没有进行中的宫缩", None, "end"
            end_at = now
            if end_at <= row["started_at"]:
                end_at = row["started_at"] + datetime.timedelta(seconds=1)
            cur.execute(
                "UPDATE contraction_records SET ended_at = %s WHERE id = %s",
                (end_at, row["id"]),
            )
            rid = row["id"]
            start_at = row["started_at"]
    finally:
        conn.close()
    dur = int((end_at - start_at).total_seconds())
    last = contraction_summary()["last_completed"]
    gap = (
        " · 间隔 " + fmt_duration_cn(last["interval_sec"])
        if last and last["interval_sec"] is not None else ""
    )
    return True, f"宫缩结束：持续 {fmt_duration_cn(dur)}{gap}", rid, "end"


def _contraction_action_response(ok, message, rid, action):
    status = 200 if ok else 409
    body = dict(ok=ok, action=action, record_id=rid, message=message, summary=contraction_summary())
    if not ok:
        body["error"] = message
    return jsonify(**body), status


@app.get("/api/contraction/summary")
def api_contraction_summary():
    try:
        return jsonify(contraction_summary())
    except Exception as e:
        return jsonify(ok=False, error=f"读取宫缩记录失败：{e}"), 500


@app.get("/api/contraction/history")
def api_contraction_history():
    """分页加载更早：返回 before(YYYY-MM-DD) 之前最近 3 个有记录的天。"""
    before = parse_iso_date(request.args.get("before"))
    if before is None:
        return jsonify(ok=False, error="before 格式应为 YYYY-MM-DD"), 400
    s = contraction_summary(before=before)
    return jsonify(ok=True, now=s["now"], days=s["days"], has_more=s["has_more"])


@app.route("/api/contraction/start", methods=["GET", "POST"])
def api_contraction_start():
    ok, message, rid, action = _contraction_start()
    return _contraction_action_response(ok, message, rid, action)


@app.route("/api/contraction/end", methods=["GET", "POST"])
def api_contraction_end():
    ok, message, rid, action = _contraction_end()
    return _contraction_action_response(ok, message, rid, action)


@app.route("/api/contraction/toggle", methods=["GET", "POST"])
def api_contraction_toggle():
    """iPhone 快捷指令推荐入口：有进行中则结束，否则开始；永远 200。"""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM contraction_records WHERE ended_at IS NULL LIMIT 1")
            has_ongoing = cur.fetchone() is not None
    finally:
        conn.close()
    ok, message, rid, action = _contraction_end() if has_ongoing else _contraction_start()
    return jsonify(
        ok=ok, action=action, record_id=rid, message=message,
        summary=contraction_summary(),
    )


@app.route("/api/contraction/<int:rid>", methods=["PATCH", "DELETE"])
def api_contraction_item(rid):
    """改开始/结束时间（PATCH，分钟粒度）或删除某条（DELETE，含进行中）。"""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, started_at, ended_at FROM contraction_records WHERE id = %s",
                (rid,),
            )
            row = cur.fetchone()
            if not row:
                return jsonify(ok=False, error="记录不存在"), 404
            if request.method == "DELETE":
                cur.execute("DELETE FROM contraction_records WHERE id = %s", (rid,))
            else:
                data = _payload()
                if "started_at" not in data and "ended_at" not in data:
                    return jsonify(ok=False, error="没有可修改的字段"), 400
                now = now_cn()
                start = (
                    parse_contraction_at(data.get("started_at"))
                    if "started_at" in data else row["started_at"]
                )
                if start is None:
                    return jsonify(ok=False, error="started_at 时间格式无法解析"), 400
                if start > now:
                    return jsonify(ok=False, error="开始时间不能晚于现在"), 400

                if "ended_at" in data:
                    raw_end = data.get("ended_at")
                    if raw_end is None or str(raw_end).strip().lower() in ("", "null"):
                        end = None      # 撤销结束，恢复进行中
                    else:
                        end = parse_contraction_at(raw_end)
                        if end is None:
                            return jsonify(ok=False, error="ended_at 时间格式无法解析"), 400
                        if end > now + datetime.timedelta(seconds=1):
                            return jsonify(ok=False, error="结束时间不能晚于现在"), 400
                else:
                    end = row["ended_at"]

                if end is not None and end <= start:
                    return jsonify(ok=False, error="结束时间要晚于开始时间"), 400
                if end is None and row["ended_at"] is not None:
                    cur.execute(
                        "SELECT id FROM contraction_records WHERE ended_at IS NULL AND id <> %s LIMIT 1",
                        (rid,),
                    )
                    if cur.fetchone():
                        return jsonify(ok=False, error="已有进行中的宫缩，无法撤销结束"), 409
                cur.execute(
                    "UPDATE contraction_records SET started_at = %s, ended_at = %s WHERE id = %s",
                    (start, end, rid),
                )
    finally:
        conn.close()
    return jsonify(ok=True, id=rid, summary=contraction_summary())


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------

def _cell_state(status):
    """月历/周图三格状态：达标 ok、未满 bad、计数中 active、其余 rest。"""
    if status == "ok":
        return "ok"
    if status == "fail":
        return "bad"
    if status == "counting":
        return "active"
    return "rest"


def selected_day_from_request(now, hours):
    """解析 ?date=YYYY-MM-DD；缺省或非法返回 None，晚于今天则收敛到今天。"""
    today_d = count_date(now, hours)
    raw = (request.args.get("date") or "").strip()
    if not raw:
        return None
    try:
        d = datetime.datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None
    if d > today_d:
        d = today_d
    return d


def build_page_context(selected_d=None):
    now = now_cn()
    hours = get_slot_hours()
    today_d = count_date(now, hours)
    rows = fetch_rows()
    an = analyze(rows, now, hours)
    sel_d = selected_d or today_d
    today_day = an["days"].get(sel_d) or build_day(
        sel_d, an["day_clusters"].get(sel_d, {}), now, hours
    )

    chart = []
    for i in range(6, -1, -1):
        d = sel_d - datetime.timedelta(days=i)
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now, hours)
        chart.append({
            "label": d.strftime("%m-%d"),
            "weekday": WEEKDAYS[d.weekday()],
            "count": day["effective"],
            "raw": day["raw"],
            "is_selected": d == sel_d,
            "is_today": d == today_d,
            "cells": [_cell_state(day["slots"][k]["status"]) for k in ("am", "pm", "ev")],
        })
    peak = max([c["count"] for c in chart] + [1])

    history = [
        an["days"][d]
        for d in sorted(an["days"].keys(), reverse=True)
        if d < today_d and an["days"][d]["raw"] > 0 and d != sel_d
    ]

    first_d = min([an["clusters"][0]["day"]] + [today_d]) if an["clusters"] else today_d

    due = get_due_date()
    gest = gestation(sel_d, due)

    return {
        **slot_view(hours),
        "authed": True,
        "today_label": f"{sel_d.month}月{sel_d.day}日 {WEEKDAYS[sel_d.weekday()]}",
        "gest_label": gest["chip_text"] if gest else None,
        "due_date_iso": due.strftime("%Y-%m-%d") if due else "",
        "today": today_day,
        "has_today_data": today_day["raw"] > 0,
        "has_qual": today_day["qual_slots"] > 0,
        "chart": chart,
        "peak": peak,
        "history": history,
        "total_raw": an["total_raw"],
        "total_minutes": an["total_minutes"],
        "sel_date_iso": sel_d.strftime("%Y-%m-%d"),
        "is_today_selected": sel_d == today_d,
        "prev_date": (sel_d - datetime.timedelta(days=1)).strftime("%Y-%m-%d"),
        "next_date": (
            (sel_d + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            if sel_d < today_d else None
        ),
        "max_date_iso": today_d.strftime("%Y-%m-%d"),
        "min_date_iso": first_d.strftime("%Y-%m-%d"),
    }


def build_raw_context(selected_d=None):
    now = now_cn()
    hours = get_slot_hours()
    today_d = count_date(now, hours)
    rows = fetch_rows()
    an = analyze(rows, now, hours)
    sel_d = selected_d or today_d
    filtered = selected_d is not None

    groups_by_day = {}
    slot_names = {k: name for k, name, _ in make_slot_defs(hours)}
    for c in an["clusters"]:
        for it in c["items"]:
            prefix = "次日 " if it["moved_at"].date() != c["day"] else ""
            groups_by_day.setdefault(c["day"], []).append({
                "time": prefix + it["moved_at"].strftime("%H:%M:%S"),
                "note": it["note"] or "",
                "slot": slot_names[c["slot"]],
            })

    raw_days = []
    day_keys = [sel_d] if filtered else sorted(groups_by_day.keys(), reverse=True)
    for d in day_keys:
        if d not in groups_by_day:
            continue
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now, hours)
        items = list(reversed(groups_by_day.get(d, [])))
        raw_days.append({
            "date_iso": d.strftime("%Y-%m-%d"),
            "label": day["label"],
            "weekday": day["weekday"],
            "is_today": d == today_d,
            "raw": day["raw"],
            "minutes": day["minutes"],
            "items": items,
        })

    sel_day = an["days"].get(sel_d) or build_day(
        sel_d, an["day_clusters"].get(sel_d, {}), now, hours
    )
    first_d = min([an["clusters"][0]["day"]] + [today_d]) if an["clusters"] else today_d

    due = get_due_date()
    gest = gestation(sel_d, due)

    return {
        **slot_view(hours),
        "authed": True,
        "today_label": f"{sel_d.month}月{sel_d.day}日 {WEEKDAYS[sel_d.weekday()]}",
        "gest_label": gest["chip_text"] if gest else None,
        "due_date_iso": due.strftime("%Y-%m-%d") if due else "",
        "sel_title": "今天" if sel_d == today_d else f"{sel_d.month}月{sel_d.day}日",
        "today_raw": sel_day["raw"],
        "today_minutes": sel_day["minutes"],
        "total_raw": an["total_raw"],
        "total_minutes": an["total_minutes"],
        "days": raw_days,
        "filtered": filtered,
        "sel_date_iso": sel_d.strftime("%Y-%m-%d"),
        "is_today_selected": sel_d == today_d,
        "prev_date": (sel_d - datetime.timedelta(days=1)).strftime("%Y-%m-%d"),
        "next_date": (
            (sel_d + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            if sel_d < today_d else None
        ),
        "max_date_iso": today_d.strftime("%Y-%m-%d"),
        "min_date_iso": first_d.strftime("%Y-%m-%d"),
    }


def _set_cookie(resp):
    resp.set_cookie(
        "fk", API_KEY, max_age=31536000, httponly=True, samesite="Lax", path="/"
    )
    return resp


@app.get("/")
@app.get("/records")
def records():
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            date_q = request.args.get("date")
            target = request.path + (f"?date={date_q}" if date_q else "")
            return _set_cookie(make_response(redirect(target)))
        return render_template("index.html", authed=False, error=None), 401
    try:
        hours = get_slot_hours()
        sel = selected_day_from_request(now_cn(), hours)
        ctx = build_page_context(sel)
    except Exception as e:
        return render_template(
            "index.html", authed=True, error=str(e), today=None,
            today_label="", gest_label=None, due_date_iso="",
            has_today_data=False, has_qual=False,
            chart=[], peak=1, history=[], total_raw=0, total_minutes=0,
            sel_date_iso="", is_today_selected=True, prev_date=None,
            next_date=None, max_date_iso="", min_date_iso="",
            **slot_view(default_slot_hours()),
        ), 500
    return render_template("index.html", error=None, **ctx)


@app.get("/records/raw")
def records_raw():
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            date_q = request.args.get("date")
            target = "/records/raw" + (f"?date={date_q}" if date_q else "")
            return _set_cookie(make_response(redirect(target)))
        return redirect("/records")
    try:
        hours = get_slot_hours()
        sel = selected_day_from_request(now_cn(), hours)
        ctx = build_raw_context(sel)
    except Exception as e:
        return render_template(
            "raw.html", authed=True, error=str(e), today_label="",
            gest_label=None, due_date_iso="",
            today_raw=0, today_minutes=0, total_raw=0, total_minutes=0, days=[],
            sel_title="今天", filtered=False, sel_date_iso="",
            is_today_selected=True, prev_date=None, next_date=None,
            max_date_iso="", min_date_iso="",
            **slot_view(default_slot_hours()),
        ), 500
    return render_template("raw.html", error=None, **ctx)


@app.post("/records/login")
def records_login():
    if request.form.get("key", "") != API_KEY:
        return render_template(
            "index.html", authed=False, error="令牌不正确"
        ), 401
    return _set_cookie(make_response(redirect("/records")))


@app.get("/records/logout")
def records_logout():
    resp = make_response(redirect("/records"))
    resp.delete_cookie("fk", path="/")
    return resp


def build_bowel_context():
    """排便页首屏上下文：孕周（跟随预产期设置）+ 初始统计数据。"""
    now = now_cn()
    gest = gestation(now.date(), get_due_date())
    return {
        "gest_label": gest["chip_text"] if gest else None,
        "summary": bowel_summary(now),
    }


@app.get("/bowel")
def bowel_page():
    """排便记录页：与 /records 共用同一令牌（fk cookie），未登录显示 401 登录卡。"""
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            return _set_cookie(make_response(redirect("/bowel")))
        return render_template("bowel.html", authed=False, error=None), 401
    try:
        ctx = build_bowel_context()
    except Exception as e:
        return render_template(
            "bowel.html", authed=True, error=str(e), gest_label=None, summary=None,
        ), 500
    return render_template("bowel.html", authed=True, error=None, **ctx)


@app.post("/bowel/login")
def bowel_login():
    if request.form.get("key", "") != API_KEY:
        return render_template("bowel.html", authed=False, error="令牌不正确"), 401
    return _set_cookie(make_response(redirect("/bowel")))


def build_contraction_context():
    """宫缩页首屏上下文：孕周（跟随预产期设置）+ 初始 summary。"""
    now = now_cn()
    gest = gestation(now.date(), get_due_date())
    return {
        "gest_label": gest["chip_text"] if gest else None,
        "summary": contraction_summary(now),
    }


@app.get("/contraction")
def contraction_page():
    """宫缩记录页：与 /records、/bowel 共用同一令牌（fk cookie）。"""
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            return _set_cookie(make_response(redirect("/contraction")))
        return render_template("contraction.html", authed=False, error=None), 401
    try:
        ctx = build_contraction_context()
    except Exception as e:
        return render_template(
            "contraction.html", authed=True, error=str(e), gest_label=None, summary=None,
        ), 500
    return render_template("contraction.html", authed=True, error=None, **ctx)


@app.post("/contraction/login")
def contraction_login():
    if request.form.get("key", "") != API_KEY:
        return render_template("contraction.html", authed=False, error="令牌不正确"), 401
    return _set_cookie(make_response(redirect("/contraction")))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8899)
