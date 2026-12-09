"""Un bot n'a pas accès au réseau.

Le moteur donne un instantané figé de la base de faits : tout ce dont un bot a
besoin est dans ``ctx.data_path``, et ses propres fichiers l'accompagnent dans
son paquet. Aller chercher autre chose en ligne — un site, une API, un serveur
personnel — sort du cadre de la ligue.

Le garde-fou est un audit hook ``sys.addaudithook`` : il ne peut pas être retiré
une fois posé, et il attrape la création de socket, la connexion et la
résolution de nom. Un hook Python n'est pas un bac à sable — un bot déterminé
peut passer par ``ctypes``. La barrière réelle est celle du noyau, une ligne
pour l'organisateur :

    unshare -rn bot-league tick --league league.db
"""

from __future__ import annotations

import sys

# Créer un socket couvre déjà tout le reste (connect, sendto, DNS passent par
# un socket) ; les autres sont là pour le message d'erreur, pas pour la sûreté.
BLOCKED_EVENTS = frozenset(
    {
        "socket.__new__",
        "socket.bind",
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendto",
    }
)

MESSAGE = (
    "bot-league: bots have no network access; read ctx.data_path or ship the "
    "data with your bot"
)


class NetworkBlocked(PermissionError):
    """Levée quand un bot essaie d'ouvrir le réseau."""


_installed = False


def block_network() -> None:
    """Interdire les sockets dans ce processus, une fois pour toutes."""
    global _installed
    if _installed:
        return

    def _hook(event: str, args: tuple) -> None:
        if event in BLOCKED_EVENTS:
            raise NetworkBlocked(MESSAGE)

    sys.addaudithook(_hook)
    _installed = True
