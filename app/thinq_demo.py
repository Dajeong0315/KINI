from flask import Blueprint, current_app


thinq_demo = Blueprint("thinq_demo", __name__)


@thinq_demo.get("/thinq", strict_slashes=False)
def demo_page():
    return current_app.send_static_file("thinq-demo/index.html")
