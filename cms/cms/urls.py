from django.contrib.auth import views as auth
from django.urls import include, path

from panel import vistas

urlpatterns = [
    path("", include("panel.urls")),
    path("entrar/", auth.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("salir/", auth.LogoutView.as_view(), name="logout"),
    path("salud", vistas.salud, name="salud"),
    path("estatico/<str:ruta>", vistas.estatico, name="estatico"),
]

handler404 = "panel.errores.no_encontrado"
handler500 = "panel.errores.error_servidor"
