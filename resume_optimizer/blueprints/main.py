# -*- coding: utf-8 -*-
"""工作台蓝图。"""
from flask import Blueprint, g, render_template

from core import security
from services import main_service

bp = Blueprint("main", __name__)


@bp.route("/")
@security.login_required
def dashboard():
    ctx = main_service.build_dashboard(g.user["id"])
    return render_template("main/dashboard.html", **ctx)
