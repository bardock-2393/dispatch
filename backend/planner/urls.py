from django.urls import path

from planner import views

urlpatterns = [
    path("plans", views.create_plan),
    path("plans/<str:thread_id>", views.plan_snapshot),
    path("plans/<str:thread_id>/stream", views.stream),
    path("plans/<str:thread_id>/corrections", views.correct),
    path("plans/<str:thread_id>/clarify", views.clarify),
    path("plans/<str:thread_id>/debug", views.debug_state),
]
