from django.urls import include, path, re_path

from planner import views

urlpatterns = [
    path("api/", include("planner.urls")),
    re_path(r"^assets/(?P<path>.*)$", views.asset),
    re_path(r"^$", views.index),
]
