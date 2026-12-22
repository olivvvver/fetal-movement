"""请求鉴权与登录 cookie 工具。"""
from flask import jsonify, make_response, request

from .config import API_KEY

OPEN_PATHS = {
    "/", "/health", "/records", "/records/login", "/records/raw",
    "/bowel", "/bowel/login", "/contraction", "/contraction/login",
}


def unauthorized():
    """统一的未鉴权 JSON 响应（401）。"""
    return jsonify(ok=False, error="unauthorized: 缺少或错误的 X-Api-Key"), 401


def require_api_key():
    """全局 API Key 鉴权：放行 OPEN_PATHS，其余校验请求头、?key= 或 fk cookie。"""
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


def set_cookie(resp):
    """给响应写入登录 cookie fk（1 年有效）。"""
    resp.set_cookie(
        "fk", API_KEY, max_age=31536000, httponly=True, samesite="Lax", path="/"
    )
    return resp
