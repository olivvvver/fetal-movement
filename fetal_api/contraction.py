"""宫缩记录：5-1-1 统计、宫缩接口与 /contraction 页面路由。"""
import datetime

from flask import (
    Blueprint, request, jsonify, redirect, make_response, render_template,
)

from .auth import set_cookie
from .config import API_KEY, WEEKDAYS
from .db import get_conn
from .settings import (
    gestation, get_due_date, now_cn, parse_bowel_at, parse_iso_date,
    payload_from_request,
)

bp = Blueprint("contraction", __name__)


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


@bp.get("/api/contraction/summary")
def api_contraction_summary():
    try:
        return jsonify(contraction_summary())
    except Exception as e:
        return jsonify(ok=False, error=f"读取宫缩记录失败：{e}"), 500


@bp.get("/api/contraction/history")
def api_contraction_history():
    """分页加载更早：返回 before(YYYY-MM-DD) 之前最近 3 个有记录的天。"""
    before = parse_iso_date(request.args.get("before"))
    if before is None:
        return jsonify(ok=False, error="before 格式应为 YYYY-MM-DD"), 400
    s = contraction_summary(before=before)
    return jsonify(ok=True, now=s["now"], days=s["days"], has_more=s["has_more"])


@bp.route("/api/contraction/start", methods=["GET", "POST"])
def api_contraction_start():
    ok, message, rid, action = _contraction_start()
    return _contraction_action_response(ok, message, rid, action)


@bp.route("/api/contraction/end", methods=["GET", "POST"])
def api_contraction_end():
    ok, message, rid, action = _contraction_end()
    return _contraction_action_response(ok, message, rid, action)


@bp.route("/api/contraction/toggle", methods=["GET", "POST"])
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


@bp.route("/api/contraction/<int:rid>", methods=["PATCH", "DELETE"])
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
                data = payload_from_request()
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


def build_contraction_context():
    """宫缩页首屏上下文：孕周（跟随预产期设置）+ 初始 summary。"""
    now = now_cn()
    gest = gestation(now.date(), get_due_date())
    return {
        "gest_label": gest["chip_text"] if gest else None,
        "summary": contraction_summary(now),
    }


@bp.get("/contraction")
def contraction_page():
    """宫缩记录页：与 /records、/bowel 共用同一令牌（fk cookie）。"""
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            return set_cookie(make_response(redirect("/contraction")))
        return render_template("contraction.html", authed=False, error=None), 401
    try:
        ctx = build_contraction_context()
    except Exception as e:
        return render_template(
            "contraction.html", authed=True, error=str(e), gest_label=None, summary=None,
        ), 500
    return render_template("contraction.html", authed=True, error=None, **ctx)


@bp.post("/contraction/login")
def contraction_login():
    if request.form.get("key", "") != API_KEY:
        return render_template("contraction.html", authed=False, error="令牌不正确"), 401
    return set_cookie(make_response(redirect("/contraction")))
