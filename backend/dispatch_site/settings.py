"""Deliberately minimal Django: no ORM models, no auth, no DRF. Plan state lives in the
LangGraph checkpointer (SQLite), which is the thing that must survive a refresh."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-not-secret")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = ["*"]
INSTALLED_APPS = ["django.contrib.staticfiles", "planner"]
MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "dispatch_site.urls"
ASGI_APPLICATION = "dispatch_site.asgi.application"
DATABASES = {}
TEMPLATES = []
STATIC_URL = "/assets/"
STATICFILES_DIRS = [BASE_DIR.parent / "frontend" / "dist" / "assets"] if (BASE_DIR.parent / "frontend" / "dist" / "assets").exists() else []
FRONTEND_INDEX = BASE_DIR.parent / "frontend" / "dist" / "index.html"
CHECKPOINT_DB = os.environ.get("DISPATCH_CHECKPOINT_DB", str(BASE_DIR / "checkpoints.sqlite3"))
DISPATCH_TODAY = os.environ.get("DISPATCH_TODAY", "2026-12-14")
USE_TZ = True
