"""Remplacer une fonction d'un module de la bibliothèque standard pour le seul module testé."""

from types import SimpleNamespace


def module_copy(mocker, module, name, **replaced):
    """Donne à `module` sa copie du module qu'il nomme `name` : ce qu'on y remplace, le reste du processus l'ignore."""
    return mocker.patch.object(module, name, SimpleNamespace(**vars(getattr(module, name)) | replaced))
