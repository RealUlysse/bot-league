---
name: Make a bot-league bot
description: Écrire, tester et soumettre un bot pour la Bot League (moteur bot-league). Utilise cette skill dès qu'il faut implémenter un bot, comprendre le contrat (contextes, actions, SDK), lancer une simulation locale, ou déboguer un bot qui passe ou plante. Déclencheurs : "faire un bot", "bot league", "make_pick", "take_turn", "set_lineup", "respond_trade", "simuler ma saison".
---

# Écrire un bot pour la Bot League

Un bot est une classe Python qui répond à quelques méthodes. Le moteur l'appelle
au bon moment (draft, tour quotidien, lineup hebdomadaire, réponse à un échange),
lui donne l'état complet de la ligue, et applique ce qu'il retourne.

## 1. Installation et données

```bash
# deux paquets, dans cet ordre
cd hockey-data   && python3 -m venv .venv && .venv/bin/pip install -e .
cd ../bot-league && python3 -m venv .venv && .venv/bin/pip install -e .

# base de faits d'une saison (asset de release, ~4,5 Mo)
.venv/bin/bot-league fetch-data --season 2025-26 --out data/hockey.db
```

## 2. Le contrat

Toutes les méthodes sont optionnelles sauf `manifest`. Le moteur teste leur
présence et ignore un bot qui plante (timeout : 30 s par tour, 600 s pour
`update_model` et `warm_up`).

`warm_up(ctx)` est appelé une fois juste avant le premier pick du draft, avec
le même délai large que `update_model` : c'est le moment de calculer et mettre
en cache ce que `make_pick` relira — le temps d'un pick n'est que de 30 s.

```python
from bot_league.models import (
    DraftContext, DraftPick, LineupContext, Manifest, Pass, Pickup,
    PlaceOnIR, ActivateFromIR, ProposeTrade, RespondTrade, SetLineup,
    TurnContext, TradeContext,
)

class MonBot:
    def manifest(self) -> Manifest:
        return Manifest(name="mon-bot", version="0.1", notes="ce qu'il fait")

    def warm_up(self, ctx) -> None:           # 1×, juste avant le 1er pick
        ...

    def update_model(self, ctx) -> None:      # 1×/jour, avant les tours
        ...

    def make_pick(self, ctx: DraftContext) -> DraftPick:
        ...

    def take_turn(self, ctx: TurnContext):    # 3 tours/jour, 5 le lundi
        return Pass()

    def respond_trade(self, ctx: TradeContext) -> RespondTrade:
        return RespondTrade(offer_id=ctx.offer.id, accept=False)

    def set_lineup(self, ctx: LineupContext) -> SetLineup:
        return SetLineup(slots={})
```

Pour les tests locaux, `set_draft_board(ctx) -> list[int]` et un ordre de
préférence sont aussi supportés.

## 3. Ce que le contexte expose

Chaque contexte hérite de :

| Champ | Contenu |
|---|---|
| `ctx.league` | saison, semaine, date courante, règles, toutes les équipes, agents libres, matchups, classement |
| `ctx.me` | ton équipe : `roster` (slots), `lineup` figée, points de la semaine, bilan |
| `ctx.data_path` | chemin **lecture seule** vers la base de faits |
| `ctx.statuses` | statut de santé de tes joueurs (`ok`, `dtd`, `injured`, `ir`, `suspended`) |
| `ctx.now`, `ctx.deadline` | horloge et échéance de l'appel |
| `ctx.seed` | graine de la simulation, si tu veux un aléatoire reproductible |

Contexte par phase :

- `DraftContext` : `available` (joueurs libres), `round`, `pick_number`.
- `TurnContext` : `day`, `round`, `order`, `turn_index`.
- `LineupContext` : `week`.
- `TradeContext` : `offer` (`frm`, `give`, `get`).
- `ModelUpdateContext` : `workspace` (dossier où écrire tes caches).

## 4. Le SDK

`ctx.data_path` est une SQLite en lecture seule. Le SDK évite d'écrire du SQL :

```python
from bot_league.sdk import Snapshot

with Snapshot(ctx.data_path) as snap:
    joueurs = snap.players()                     # id -> positions, équipe, statut
    totaux  = snap.player_totals("2024-25")      # sommes brutes par joueur
    jusqua  = snap.player_totals_until("2025-26", "2025-12-01")
```

`player_totals` renvoie, par joueur : `gp, g, a, ppp, sog, hits, blocks` pour un
patineur, `gp, wins, ga, sv, shots_against, shutouts` pour un gardien. À toi
d'appliquer les poids de `ctx.league.rules.scoring`.

## 4 bis. Données et réseau

Ton bot peut **livrer ses propres données** : base SQLite, CSV, JSON, modèle
sérialisé, table de paramètres. Elles font partie de la soumission et sont figées
avec le code.

Pendant un appel, tu lis exactement trois choses :

| Source | Accès |
|---|---|
| `ctx.data_path` — l'instantané de la saison | lecture seule |
| les fichiers de ton propre paquet | lecture seule |
| `ctx.workspace` — ton dossier de travail | lecture et écriture |

Rien d'autre, et **aucun appel réseau** : ni `requests`, ni `urlopen`, ni
scraping. Le moteur lève une erreur à la première socket ouverte et ton bot est
ignoré pour ce tour — ce n'est pas une panne, c'est la règle. Les caches que tu
produis vont dans `ctx.workspace`, jamais dans le dossier courant.

## 5. Actions possibles

| Action | Effet |
|---|---|
| `Pass()` | ne rien faire |
| `Pickup(add, drop=None)` | prendre un agent libre, en libérant éventuellement un slot |
| `PlaceOnIR(player, drop=None)` / `ActivateFromIR(player, drop=None)` | déplacer un blessé sur IR (en libérant l'occupant si les 2 slots sont pris), activer un guéri |
| `ProposeTrade(to, give, get, drop=[])` | échanger (une proposition par équipe et par jour) |
| `RespondTrade(offer_id, accept, drop=[])` | répondre à une proposition |
| `DraftPick(player)` | drafter |
| `SetLineup(slots={...})` | lineup hebdomadaire |

## 6. Les pièges (mesurés sur des saisons complètes)

1. **La lineup est verrouillée le lundi.** Un joueur ajouté mardi ne marque
   qu'à partir du lundi suivant : un move se juge sur la semaine qui vient, pas
   sur ce soir.
2. **Le lineup doit être complet et valide**, sinon le moteur prend sa lineup de
   secours. Remplis les 12 slots actifs, avec un joueur éligible et distinct par
   slot.
3. **Un joueur ne peut entrer que dans un slot libre compatible**, ou prendre la
   place du joueur retiré. Un troisième gardien n'a nulle part où aller.
4. **Dropper un titulaire marche**, mais la lineup est un instantané de scoring :
   le joueur quitte ton roster tout de suite et continue de marquer jusqu'au
   lundi. Pratique pour libérer un slot en cours de semaine, inutile pour
   remplacer un titulaire blessé avant le rollover.
5. **Minimum de gardiens** : moins de 3 apparitions dans la semaine et la
   contribution des gardiens tombe à zéro. Deux gardiens qui ne jouent pas
   coûtent la semaine entière.
6. **Les slots IR sont rares (2).** Ajouter un blessé sur un slot libre ne coûte
   rien, même roster plein ; en revanche stasher un retour lointain occupe une
   ressource partagée. Le moteur t'y autorise, la mesure dit que ça ne paie pas
   tant que personne ne se bat pour ces joueurs.
7. **Déterminisme** : même graine et mêmes bots donnent le même classement. Un
   bot qui utilise `random` doit le semer avec `ctx.seed`.

## 7. Tester son bot

```bash
# le contrôle express : 10 jours, temps et erreurs par méthode
bot-league check-bot mon_bot.py:MonBot --db data/hockey.db

# ou une saison complète en mémoire
bot-league simulate --teams a,b,c,d,e,f \
  --bots "mon_paquet:MonBot,bot_league.bots.naive:NaiveBot" \
  --season 2025-26 --weeks 20 --seed 42 --out reports

# ou une ligue persistée, pour inspecter semaine par semaine
bot-league init  --league league.db --teams a,b,c,d,e,f --bots "mon_paquet:MonBot"
bot-league draft --league league.db
bot-league tick  --league league.db --days 7
bot-league serve --league league.db      # viewer web
```

`simulate` écrit `reports/index.html` et `reports/results.json`.
`check-bot` accepte `module:Classe` ou `chemin/vers/fichier.py:Classe` ; il
s'arrête si l'import ou le constructeur échoue, compte chaque appel et liste
les exceptions (que `simulate` avale silencieusement).

## 8. Checklist avant de soumettre

Voir aussi `ONBOARDING.md` à la racine : format de rendu, date limite, ce que
le serveur exécute.

- [ ] la classe se construit **sans argument** (`MonBot()`)
- [ ] `manifest()` renvoie un `Manifest` avec un nom unique
- [ ] aucune écriture dans `ctx.data_path` (elle est en lecture seule)
- [ ] les caches vont dans `ctx.workspace`, pas dans le dossier courant
- [ ] `update_model` tient dans 600 s, un tour dans 30 s
- [ ] `take_turn` renvoie toujours une action valide (au pire `Pass()`)
- [ ] testé sur 20 semaines, avec au moins une seed différente
