import re

from django import forms

from .models import Area, ConfiguracionSeguridad, FiltroDelegacion, Regla, Responsable


# ==========================================================
# ÁREA
# ==========================================================

class AreaForm(forms.ModelForm):

    class Meta:
        model = Area
        fields = ("nombre", "descripcion", "miembros", "activa")
        labels = {"descripcion": "Descripción"}
        widgets = {
            "nombre": forms.TextInput(attrs={"class": "form-control", "placeholder": "Ejemplo: Redes"}),
            "descripcion": forms.TextInput(attrs={"class": "form-control"}),
            "miembros": forms.CheckboxSelectMultiple(),
            "activa": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        campo = self.fields["miembros"]
        campo.queryset = Responsable.objects.filter(activo=True).order_by("nombre")
        campo.label_from_instance = lambda r: f"{r.nombre} ({r.correo})"


# ==========================================================
# RESPONSABLE
# ==========================================================

class ResponsableForm(forms.ModelForm):

    class Meta:
        model = Responsable

        fields = (
            "nombre",
            "correo",
            "cargo",
            "dependencia",
            "usuario",
            "activo",
        )

        labels = {
            "usuario": "Usuario del sistema",
        }

        help_texts = {
            "usuario": (
                "Usuario que atiende lo que se delega a este responsable: verá "
                "esos radicados en su bandeja y recibirá las notificaciones. Si "
                "lo deja vacío, solo se enlaza cuando el correo del usuario "
                "coincide con el del responsable."
            ),
        }

        widgets = {
            "nombre": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),

            "usuario": forms.Select(
                attrs={
                    "class": "form-select",
                }
            ),

            "correo": forms.EmailInput(
                attrs={
                    "class": "form-control",
                }
            ),

            "cargo": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),

            "dependencia": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),

            "activo": forms.CheckboxInput(
                attrs={
                    "class": "form-check-input",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        campo = self.fields["usuario"]
        campo.queryset = campo.queryset.filter(is_active=True).order_by("username")
        campo.label_from_instance = lambda u: (
            f"{u.get_full_name().strip() or u.username} ({u.username}"
            + (f" · {u.email}" if u.email else "") + ")"
        )


# ==========================================================
# REGLA
# ==========================================================

class ReglaForm(forms.ModelForm):

    class Meta:
        model = Regla

        fields = (
            "palabra",
            "coincidencia",
            "prioridad",
            "responsable",
            "activa",
        )

        widgets = {
            "palabra": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ejemplo: redes",
                }
            ),

            "coincidencia": forms.Select(
                attrs={
                    "class": "form-select",
                }
            ),

            "prioridad": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 0,
                }
            ),

            "responsable": forms.Select(
                attrs={
                    "class": "form-select",
                }
            ),

            "activa": forms.CheckboxInput(
                attrs={
                    "class": "form-check-input",
                }
            ),
        }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.fields["coincidencia"].required = False
        self.fields["prioridad"].required = False

        self.fields["responsable"].queryset = (
            Responsable.objects
            .filter(activo=True)
            .order_by("nombre", "correo")
        )

        self.fields["responsable"].label_from_instance = (
            lambda responsable:
            f"{responsable.nombre} - {responsable.correo}"
        )

    def clean_coincidencia(self):
        # Si no se envía (formularios anteriores), se conserva la actual o "exacta".
        return (
            self.cleaned_data.get("coincidencia")
            or (self.instance.coincidencia if self.instance.pk else "EXACTA")
        )

    def clean_prioridad(self):
        # Vacía: se conserva la actual o 100 (la menor precedencia habitual).
        prioridad = self.cleaned_data.get("prioridad")
        if prioridad is None:
            return self.instance.prioridad if self.instance.pk else 100
        return prioridad


class FiltroDelegacionForm(forms.ModelForm):

    class Meta:
        model = FiltroDelegacion
        fields = ("palabra", "coincidencia")
        widgets = {
            "palabra": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ejemplo: promoción, oferta o publicidad",
                }
            ),
            "coincidencia": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["coincidencia"].required = False

    def clean_coincidencia(self):
        return self.cleaned_data.get("coincidencia") or "EXACTA"

# ==========================================================
# CONFIGURACIÓN DE SEGURIDAD
# ==========================================================

_PATRON_DOMINIO = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")


def _validar_lista(valor, permitir_correos):
    errores = []
    for entrada in ConfiguracionSeguridad.lista(valor):
        dominio = entrada.lstrip("@.")
        if "@" in dominio:
            if not permitir_correos:
                errores.append(entrada)
                continue
            usuario, _, dominio = dominio.rpartition("@")
            if not usuario:
                errores.append(entrada)
                continue
        if not _PATRON_DOMINIO.match(dominio):
            errores.append(entrada)
    if errores:
        raise forms.ValidationError("No son válidos: " + ", ".join(errores[:10]))
    return "\n".join(ConfiguracionSeguridad.lista(valor))


class ConfiguracionSeguridadForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionSeguridad
        fields = (
            "dominios_confianza", "bloqueados", "palabras_sospechosas",
            "umbral_sospechoso", "umbral_peligroso",
        )
        widgets = {
            "dominios_confianza": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "bloqueados": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "palabras_sospechosas": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "umbral_sospechoso": forms.NumberInput(attrs={"class": "form-control", "min": 1, "max": 100}),
            "umbral_peligroso": forms.NumberInput(attrs={"class": "form-control", "min": 1, "max": 100}),
        }

    def clean_dominios_confianza(self):
        valor = _validar_lista(self.cleaned_data.get("dominios_confianza"), permitir_correos=False)
        if not valor:
            raise forms.ValidationError("Indique al menos un dominio de confianza (p. ej. unal.edu.co).")
        return valor

    def clean_bloqueados(self):
        return _validar_lista(self.cleaned_data.get("bloqueados"), permitir_correos=True)

    def clean_palabras_sospechosas(self):
        return "\n".join(ConfiguracionSeguridad.lista(self.cleaned_data.get("palabras_sospechosas")))

    def clean(self):
        datos = super().clean()
        sospechoso, peligroso = datos.get("umbral_sospechoso"), datos.get("umbral_peligroso")
        if sospechoso is not None and not 1 <= sospechoso <= 100:
            self.add_error("umbral_sospechoso", "Debe estar entre 1 y 100.")
        if peligroso is not None and not 1 <= peligroso <= 100:
            self.add_error("umbral_peligroso", "Debe estar entre 1 y 100.")
        if sospechoso is not None and peligroso is not None and sospechoso >= peligroso:
            self.add_error("umbral_peligroso", "Debe ser mayor que el puntaje para «sospechoso».")
        return datos
