from PIL import Image, UnidentifiedImageError
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import LoginForm
from .models import FirmaUsuario


class UsuarioLogin(LoginView):

    template_name = "usuarios/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class UsuarioLogout(LogoutView):

    next_page = reverse_lazy("login")

# ==========================================================
# FIRMA DEL USUARIO (Consultor / Administrador)
# ==========================================================


_TAMANO_MAXIMO_FIRMA = 2 * 1024 * 1024  # 2 MB
_EXTENSIONES_FIRMA = (".png", ".jpg", ".jpeg")


def puede_firmar(user):
    """Consultor, Administrador o superusuario."""
    return bool(user and user.is_authenticated) and (
        user.is_superuser
        or user.groups.filter(name__in=["Consultor", "Administrador"]).exists()
    )


@login_required
def mi_firma(request):
    if not puede_firmar(request.user):
        raise PermissionDenied("Solo Consultor o Administrador firman consecutivos.")

    firma = FirmaUsuario.objects.filter(usuario=request.user).first()

    if request.method == "POST":
        archivo = request.FILES.get("imagen")
        nombre = (archivo.name if archivo else "").lower()
        if not archivo:
            messages.error(request, "Seleccione la imagen de su firma.")
        elif not nombre.endswith(_EXTENSIONES_FIRMA):
            messages.error(request, "La firma debe ser una imagen PNG o JPG.")
        elif archivo.size > _TAMANO_MAXIMO_FIRMA:
            messages.error(request, "La imagen no puede superar 2 MB.")
        else:
            try:
                Image.open(archivo).verify()
                archivo.seek(0)
            except (UnidentifiedImageError, OSError):
                messages.error(request, "El archivo no es una imagen válida.")
                return redirect("mi_firma")

            anterior = firma.imagen.name if firma and firma.imagen else ""
            firma = firma or FirmaUsuario(usuario=request.user)
            firma.imagen = archivo
            firma.save()
            if anterior and anterior != firma.imagen.name:
                firma.imagen.storage.delete(anterior)
            messages.success(request, "Firma guardada. Se usará en los documentos que usted firme.")
            siguiente = request.POST.get("next", "")
            if siguiente and url_has_allowed_host_and_scheme(
                siguiente, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(siguiente)
            return redirect("mi_firma")

    return render(
        request,
        "usuarios/mi_firma.html",
        {"firma": firma, "next": request.GET.get("next", "")},
    )


@login_required
def ver_mi_firma(request):
    """Entrega la imagen de la firma solo a su dueño (vista previa)."""
    firma = FirmaUsuario.objects.filter(usuario=request.user).first()
    if not firma or not firma.imagen:
        raise Http404("Sin firma")
    return FileResponse(firma.imagen.open("rb"))
