"""Loaders de données — délégués au package ``hockey_data``.

Le schéma et les lectures vivent dans `hockey-data` : le moteur de ligue ne
possède aucune table, il lit la base de faits qu'on lui donne.
"""

from hockey_data.data import *  # noqa: F401,F403
