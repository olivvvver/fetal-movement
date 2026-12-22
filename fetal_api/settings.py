"""应用设置、时段、预产期/孕周与通用请求工具。"""
import json
import datetime

from flask import request

from .config import TZ_CN
from .db import get_conn


# 早中晚时段设置：三个起始整点可调；上午起点同时是计数日起点（此前记录归前一天晚上）
SLOT_STARTS_KEY = "slot_starts"
SLOT_KEYS = ("am", "pm", "ev")
SLOT_NAMES = {"am": "上午", "pm": "下午", "ev": "晚上"}
DEFAULT_SLOT_HOURS = {"am": 5, "pm": 12, "ev": 18}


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


def now_cn():
    """当前北京时间（naive datetime，+08:00）。"""
    return datetime.datetime.now(TZ_CN).replace(tzinfo=None)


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


def payload_from_request():
    """读取写接口参数：JSON 优先，其次表单。"""
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return request.form.to_dict()
    return {}
