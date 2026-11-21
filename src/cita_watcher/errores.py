"""Errores que la CLI muestra al usuario tal cual (sin traza).

Los mensajes nunca incluyen datos personales: como mucho el alias del titular o el
nombre de la búsqueda.
"""


class ErrorUsuario(Exception):
    """Orden inválida o imposible de cumplir. La CLI termina con código 1."""


class ErrorMigracion(Exception):
    """El esquema de la base de datos no es el que espera esta imagen."""


class ErrorConfiguracion(Exception):
    """Falta o es inválida una variable de entorno."""
