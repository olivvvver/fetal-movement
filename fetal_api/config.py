"""应用运行配置与通用时间/星期常量（均来自环境变量或固定口径）。"""
import os
import datetime

DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_USER = os.environ.get("DB_USER", "root")
DB_PASS = os.environ["DB_PASSWORD"]
DB_NAME = os.environ.get("DB_NAME", "fetal_movement")
API_KEY = os.environ["API_KEY"]

TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
