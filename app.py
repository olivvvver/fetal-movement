"""胎动记录 HTTP 服务入口。

组装 Flask 应用：注册胎动（movement）、排便（bowel）、宫缩（contraction）三个业务蓝图，
挂载全局 API Key 鉴权与 /health；页面与接口实现分别在同名模块中。
"""
from flask import Flask, jsonify

from fetal_api.auth import require_api_key
from fetal_api.bowel import bp as bowel_bp
from fetal_api.contraction import bp as contraction_bp
from fetal_api.db import get_conn
from fetal_api.movement import bp as movement_bp

app = Flask(__name__)
app.before_request(require_api_key)
app.register_blueprint(movement_bp)
app.register_blueprint(bowel_bp)
app.register_blueprint(contraction_bp)


@app.get("/health")
def health():
    """健康检查：能连上 MySQL 即 db=up。"""
    try:
        conn = get_conn()
        conn.close()
        return jsonify(ok=True, db="up")
    except Exception as e:
        return jsonify(ok=False, db="down", error=str(e)), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8899)
