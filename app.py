"""
胎动记录 HTTP API
用于接收 iPhone 快捷指令发来的胎动时间并写入 MySQL (fetal_movement.movement_log)

认证：请求头 X-Api-Key，或 ?key= 查询参数
页面：/records 汇总页（段涛口径统计），/records/raw 原始数据页（首次需输入令牌，之后走 cookie）
"""
import os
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
COUNT_DAY_START_HOUR = 5        # 计数日从 05:00 开始；00:00-04:59 归前一天晚上
MERGE_GAP_SECONDS = 300         # 相邻两次间隔 <=5 分钟算同一串（同一次）
SESSION_LIMIT_MINUTES = 60      # 每个时段从第一次胎动起算 1 小时
PASS_COUNT = 3                  # 1 小时内满 3 次达标
SLOTS = (
    ("am", "上午", "05–12"),
    ("pm", "下午", "12–18"),
    ("ev", "晚上", "18–05"),
)

OPEN_PATHS = {"/health", "/records", "/records/login", "/records/raw"}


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


def count_date(dt):
    """计数日：05:00 之前算前一天。"""
    return (dt - datetime.timedelta(hours=COUNT_DAY_START_HOUR)).date()


def slot_key(dt):
    h = dt.hour
    if 5 <= h < 12:
        return "am"
    if 12 <= h < 18:
        return "pm"
    return "ev"


def slot_bounds(day):
    base = datetime.datetime.combine(day, datetime.time(0, 0))
    return {
        "am": (base + datetime.timedelta(hours=5), base + datetime.timedelta(hours=12)),
        "pm": (base + datetime.timedelta(hours=12), base + datetime.timedelta(hours=18)),
        "ev": (base + datetime.timedelta(hours=18), base + datetime.timedelta(hours=29)),
    }


def merge_clusters(rows):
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
        c["day"] = count_date(c["start"])
        c["slot"] = slot_key(c["start"])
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


def build_slot(day, key, name, rng, cl, bounds, now):
    slot_start, slot_end = bounds
    count = len(cl)
    raw = sum(c["n"] for c in cl)
    minutes = sum(c["minutes"] for c in cl)
    qual_index = None
    qual_at = None
    window_end = None
    inwin = 0
    if count:
        window_end = cl[0]["start"] + datetime.timedelta(minutes=SESSION_LIMIT_MINUTES)
        if count >= PASS_COUNT and cl[PASS_COUNT - 1]["start"] <= window_end:
            qual_index = PASS_COUNT - 1
            qual_at = cl[PASS_COUNT - 1]["start"]
        inwin = sum(1 for c in cl if c["start"] <= window_end)

    if count:
        start = cl[0]["start"]
        if qual_index is not None:
            status, label = "ok", "达标"
            sub = f"{start:%H:%M} 起数 · 第 3 次在 {qual_at:%H:%M}"
        elif now < window_end:
            status, label = "counting", "计数中"
            remain = max(1, int(math.ceil((window_end - now).total_seconds() / 60.0)))
            sub = f"{start:%H:%M} 起数 · 还差 {max(1, PASS_COUNT - count)} 次 · 剩 {remain} 分钟"
        else:
            status, label = "fail", "未满 3 次"
            extra = count - inwin
            sub = f"{start:%H:%M} 起数 · 1 小时内 {inwin} 次"
            if extra > 0:
                sub += f"，之后又动 {extra} 次"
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
        "qual_index": qual_index, "qual_at": qual_at,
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


def build_day(day, day_clusters, now):
    bounds = slot_bounds(day)
    slot_list = []
    for key, name, rng in SLOTS:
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


def analyze(rows, now=None):
    """rows 必须按 moved_at, id 升序。返回全量统计结构。"""
    now = now or now_cn()
    today_d = count_date(now)
    clusters = merge_clusters(rows)

    day_clusters = {}
    for c in clusters:
        day_clusters.setdefault(c["day"], {}).setdefault(c["slot"], []).append(c)

    days = {}
    for d in set(day_clusters.keys()) | {today_d}:
        days[d] = build_day(d, day_clusters.get(d, {}), now)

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
        an = analyze(rows)

        # 定位刚插入的这条属于哪一串、本时段第几次
        target = None
        for c in an["clusters"]:
            for pos, it in enumerate(c["items"]):
                if it["id"] == new_id:
                    target = (c, pos)
                    break
            if target:
                break

        day_obj = an["days"].get(count_date(moved_at))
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
        elif idx < PASS_COUNT:
            suffix = f"（还差 {PASS_COUNT - idx} 次达标）"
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


@app.get("/")
def index():
    return jsonify(
        ok=True,
        service="fetal-movement-api",
        endpoints=[
            "GET  /api/movement/add?note=xxx&at=2026-12-14 19:45:00&minutes_ago=5",
            "POST /api/movement  {moved_at, note, minutes_ago}",
            "GET  /api/movement/today",
            "GET  /api/movement/recent?n=10",
            "GET  /records      汇总页（段涛口径：5 分钟归并 / 三个时段 / 1 小时内满 3 次达标）",
            "GET  /records/raw  原始数据页（全部原始记录 + 今天/累计 下数与分钟数）",
        ],
    )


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
    """读取 / 保存应用设置：目前只有预产期 due_date（POST 空字符串表示清除）。"""
    if request.method == "GET":
        due = get_due_date()
        return jsonify(ok=True, due_date=due.strftime("%Y-%m-%d") if due else None)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form
    raw = str(data.get("due_date") or "").strip()
    if raw == "":
        save_setting(DUE_KEY, None)
        return jsonify(ok=True, due_date=None, message="已清除预产期")
    d = parse_iso_date(raw)
    if d is None:
        return jsonify(ok=False, error="预产期格式应为 YYYY-MM-DD"), 400
    save_setting(DUE_KEY, d.strftime("%Y-%m-%d"))
    gest = gestation(count_date(now_cn()), d)
    return jsonify(
        ok=True,
        due_date=d.strftime("%Y-%m-%d"),
        gest_today=gest["chip_text"] if gest else None,
        message="已保存预产期",
    )


@app.get("/api/movement/calendar")
def api_calendar():
    """月历数据：某月每日三时段达标状态（三格）+ 孕周 + 可选/可翻月范围。"""
    now = now_cn()
    today_d = count_date(now)
    try:
        view = datetime.datetime.strptime(
            (request.args.get("month") or "").strip(), "%Y-%m"
        ).date().replace(day=1)
    except ValueError:
        view = today_d.replace(day=1)

    rows = fetch_rows()
    an = analyze(rows, now)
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
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now)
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
# 页面
# ---------------------------------------------------------------------------

def _cell_state(status):
    if status == "ok":
        return "ok"
    if status == "fail":
        return "bad"
    return "rest"


def selected_day_from_request(now):
    """解析 ?date=YYYY-MM-DD；缺省或非法返回 None，晚于今天则收敛到今天。"""
    today_d = count_date(now)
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
    today_d = count_date(now)
    rows = fetch_rows()
    an = analyze(rows, now)
    sel_d = selected_d or today_d
    today_day = an["days"].get(sel_d) or build_day(
        sel_d, an["day_clusters"].get(sel_d, {}), now
    )

    chart = []
    for i in range(6, -1, -1):
        d = sel_d - datetime.timedelta(days=i)
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now)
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
    today_d = count_date(now)
    rows = fetch_rows()
    an = analyze(rows, now)
    sel_d = selected_d or today_d
    filtered = selected_d is not None

    groups_by_day = {}
    slot_names = {k: name for k, name, _ in SLOTS}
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
        day = an["days"].get(d) or build_day(d, an["day_clusters"].get(d, {}), now)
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
        sel_d, an["day_clusters"].get(sel_d, {}), now
    )
    first_d = min([an["clusters"][0]["day"]] + [today_d]) if an["clusters"] else today_d

    due = get_due_date()
    gest = gestation(sel_d, due)

    return {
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


@app.get("/records")
def records():
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            date_q = request.args.get("date")
            target = "/records" + (f"?date={date_q}" if date_q else "")
            return _set_cookie(make_response(redirect(target)))
        return render_template("records.html", authed=False, error=None), 401
    try:
        sel = selected_day_from_request(now_cn())
        ctx = build_page_context(sel)
    except Exception as e:
        return render_template(
            "records.html", authed=True, error=str(e), today=None,
            today_label="", gest_label=None, due_date_iso="",
            has_today_data=False, has_qual=False,
            chart=[], peak=1, history=[], total_raw=0, total_minutes=0,
            sel_date_iso="", is_today_selected=True, prev_date=None,
            next_date=None, max_date_iso="", min_date_iso="",
        ), 500
    return render_template("records.html", error=None, **ctx)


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
        sel = selected_day_from_request(now_cn())
        ctx = build_raw_context(sel)
    except Exception as e:
        return render_template(
            "raw.html", authed=True, error=str(e), today_label="",
            gest_label=None, due_date_iso="",
            today_raw=0, today_minutes=0, total_raw=0, total_minutes=0, days=[],
            sel_title="今天", filtered=False, sel_date_iso="",
            is_today_selected=True, prev_date=None, next_date=None,
            max_date_iso="", min_date_iso="",
        ), 500
    return render_template("raw.html", error=None, **ctx)


@app.post("/records/login")
def records_login():
    if request.form.get("key", "") != API_KEY:
        return render_template(
            "records.html", authed=False, error="令牌不正确"
        ), 401
    return _set_cookie(make_response(redirect("/records")))


@app.get("/records/logout")
def records_logout():
    resp = make_response(redirect("/records"))
    resp.delete_cookie("fk", path="/")
    return resp


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8899)
