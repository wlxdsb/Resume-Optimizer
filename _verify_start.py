"""迁移后启动验证：迁移 → 应用启动（lifespan）→ 健康检查与关键页面。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT = Path(r"C:\Users\HP\Documents\Trae-CN\2026-12-19\resume_optimizer")
sys.path.insert(0, str(PROJECT))
os.chdir(PROJECT)
os.environ.setdefault("APP_SECRET_KEY", "verify-secret-key")
os.environ.setdefault("ADMIN_PASSWORD", "Admin123456")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.migrate import run_migrations  # noqa: E402
from app.main import app  # noqa: E402


def main() -> int:
    run_migrations()
    with TestClient(app) as client:
        health = client.get("/health")
        print("health:", health.status_code, health.json())
        print("login page:", client.get("/login").status_code)
        print("register page:", client.get("/register").status_code)
        unauth = client.get("/", follow_redirects=False)
        print("workbench unauth:", unauth.status_code, unauth.headers.get("location"))
        token_page = client.get("/login").text
        import re

        token = re.search(r'name="csrf_token" value="([^"]+)"', token_page).group(1)
        login = client.post(
            "/login",
            data={"csrf_token": token, "account": "admin", "password": "Admin123456"},
            follow_redirects=False,
        )
        print("admin login:", login.status_code, login.headers.get("location"))
        print("dashboard:", client.get("/admin").status_code)
        print("workbench:", client.get("/").status_code)
        print("resumes:", client.get("/resumes").status_code)
        print("jobs:", client.get("/jobs").status_code)
        print("analyses history:", client.get("/analyses/history").status_code)
        print("generate records:", client.get("/generate/records").status_code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
