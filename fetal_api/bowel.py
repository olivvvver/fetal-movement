"""排便记录：bowel_records 读写、统计接口与 /bowel 页面路由。"""
import datetime

from flask import (
    Blueprint, request, jsonify, redirect, make_response, render_template,
)

from .auth import set_cookie
from .config import API_KEY, WEEKDAYS
from .db import get_conn
from .settings import (
    gestation, get_due_date, now_cn, parse_bowel_at, payload_from_request,
)

bp = Blueprint("bowel", __name__)


# ---------------------------------------------------------------------------
# 排便记录（bowel_records 表；孕期个人记录，只存时间 + 量）
# ---------------------------------------------------------------------------


BOWEL_WARN_HOURS = 48                    # 超过该小时数未排便 => 首页警示态
BOWEL_AMOUNTS = ("small", "medium", "large")
BOWEL_AMOUNT_LABELS = {"small": "少", "medium": "正常", "large": "多"}
BOWEL_RECENT_LIMIT = 10                  # 最近记录列表条数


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


@bp.get("/api/bowel/summary")
def api_bowel_summary():
    try:
        return jsonify(bowel_summary())
    except Exception as e:
        return jsonify(ok=False, error=f"读取排便记录失败：{e}"), 500


@bp.post("/api/bowel")
def api_bowel_add():
    """新增一条排便记录：amount 必填 small/medium/large；recorded_at 缺省为当前时间，不得晚于现在。"""
    data = payload_from_request()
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


@bp.route("/api/bowel/<int:rid>", methods=["PATCH", "DELETE"])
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
                data = payload_from_request()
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


def build_bowel_context():
    """排便页首屏上下文：孕周（跟随预产期设置）+ 初始统计数据。"""
    now = now_cn()
    gest = gestation(now.date(), get_due_date())
    return {
        "gest_label": gest["chip_text"] if gest else None,
        "summary": bowel_summary(now),
    }


@bp.get("/bowel")
def bowel_page():
    """排便记录页：与 /records 共用同一令牌（fk cookie），未登录显示 401 登录卡。"""
    cookie_key = request.cookies.get("fk") or ""
    query_key = request.args.get("key") or ""
    if cookie_key != API_KEY:
        if query_key == API_KEY:
            return set_cookie(make_response(redirect("/bowel")))
        return render_template("bowel.html", authed=False, error=None), 401
    try:
        ctx = build_bowel_context()
    except Exception as e:
        return render_template(
            "bowel.html", authed=True, error=str(e), gest_label=None, summary=None,
        ), 500
    return render_template("bowel.html", authed=True, error=None, **ctx)


@bp.post("/bowel/login")
def bowel_login():
    if request.form.get("key", "") != API_KEY:
        return render_template("bowel.html", authed=False, error="令牌不正确"), 401
    return set_cookie(make_response(redirect("/bowel")))
