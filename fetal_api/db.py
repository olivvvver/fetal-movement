"""MySQL 连接工具（所有模块共用）。"""
import pymysql

from .config import DB_HOST, DB_PORT, DB_USER, DB_PASS, DB_NAME


def get_conn():
    """创建并返回一个 MySQL 连接（utf8mb4、autocommit、字典游标）。"""
    return pymysql.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASS,
        database=DB_NAME, charset="utf8mb4", autocommit=True,
        cursorclass=pymysql.cursors.DictCursor,
    )
