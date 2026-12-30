from django.urls import path
from . import views

app_name = "inventory"
urlpatterns = [
    path("", views.inventory_home, name="home"),
    path("items/new/", views.item_create, name="item_create"),
    path("warehouses/new/", views.warehouse_create, name="warehouse_create"),
    path("movements/new/", views.movement_create, name="movement_create"),
    path("movements/<int:movement_id>/post/", views.movement_post, name="movement_post"),
    path("export/<str:file_type>/", views.inventory_export, name="export"),
]
