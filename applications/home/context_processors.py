from .avisos import avisos_de


def avisos(request):
    """Avisos pendientes del usuario para la campana del encabezado."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    lista = avisos_de(request.user)
    return {
        "avisos_usuario": lista,
        "avisos_total": sum(a["cantidad"] for a in lista),
    }
