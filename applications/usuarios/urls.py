from django.urls import path

from .views import UsuarioLogin
from .views import UsuarioLogout
from .views import mi_firma, ver_mi_firma

urlpatterns = [

    path(
        "login/",
        UsuarioLogin.as_view(),
        name="login"
    ),

    path(
        "logout/",
        UsuarioLogout.as_view(),
        name="logout"
    ),

    path("mi-firma/", mi_firma, name="mi_firma"),
    path("mi-firma/imagen/", ver_mi_firma, name="ver_mi_firma"),

]