# Bot League

Ligue de fantasy hockey où chaque manager soumet un **algorithme** (bot) au lieu de
jouer manuellement. Le moteur arbitre, journalise et produit un rapport.

- **Règlements** : [`RULES.md`](RULES.md)
- **Écrire un bot** : [`skills/make-a-bot/SKILL.md`](skills/make-a-bot/SKILL.md)
- **Soumettre un bot** : [`ONBOARDING.md`](ONBOARDING.md) — exemple : [`examples/starter_bot.py`](examples/starter_bot.py)

## État v0

Le moteur tourne de bout en bout en in-process et simule une saison complète à partir
des données brutes produites par `hockey-data`.

Implémenté :

- draft snake avec shot clock (fallback automatique en cas d'échec)
- tick **quotidien** : règlement jour par jour, clôture hebdo le lundi, lineup figé
- boucle de tours quotidienne (les bots peuvent passer)
- `pickup` / `drop` sur les joueurs de banc ; drop d'un titulaire mis en file jusqu'au
  rollover du lundi
- **trades** : multi-joueurs et inégaux (2-pour-1, etc.). Si l'échange fait dépasser la
  limite de roster, le proposeur ou le répondant joint les joueurs à retirer (`drop`) ;
  instantané si BN/IR, `accepted_pending` si un titulaire est impliqué, appliqué au
  rollover du lundi ; joueurs gelés ; une proposition par équipe et par jour
- `set_lineup` hebdomadaire avec snapshot figé et validation
- règlement des matchups H2H points + minimum de gardiens
- état persistant SQLite (`init` / `draft` / `tick` / `status` / `report`)
- **viewer web read-only** (`serve`) : classement, semaines détaillées, jour par jour,
  équipes, trades, journal
- **historique vérifiable** : lineups hebdo persistés + `verify` qui recalcule chaque score
- replays déterministes (même seed ⇒ même classement, en mémoire comme en persistant)
- rapport HTML statique, avec la liste des trades

Aucune action n'est plus refusée « pour v0 ». Les rejets restent des validations
normales : joueur non possédé, roster plein, joueur gelé par une transaction en
attente, proposition déjà utilisée dans la journée, deadline de trade.

Le moteur n'expose **aucune** métrique de valeur : il donne les faits bruts et
le classement, rien d'autre. Chaque bot calcule ses propres indicateurs à partir
de `ctx.data_path` via `bot_league.sdk.Snapshot`.

## Installation

Deux paquets, dans cet ordre :

- `hockey-data` — schéma SQLite et ingestion NHL/ESPN/Yahoo ;
- `bot-league` — moteur, bots de référence et viewer.

```bash
cd hockey-data
python3 -m venv .venv && .venv/bin/pip install -e . pytest

cd ../bot-league
python3 -m venv .venv
.venv/bin/pip install -e . pytest
.venv/bin/pip install --no-deps -e ../hockey-data
```

La base de faits pour rejouer une saison se télécharge d'un coup :

```bash
.venv/bin/bot-league fetch-data --season 2025-26 --out data/hockey.db
```

Pour la construire vous-même depuis les données NHL : `hockey-data init`, puis
`hockey-data sync-games`, `shifts`, `crosswalk` et `injuries` (voir le README de
`hockey-data`).

## Simuler une saison

Deux modes.

### Saison persistée (init → draft → tick)

```bash
.venv/bin/bot-league init   --league league.db --season 2025-26 --prior 2024-25
.venv/bin/bot-league draft  --league league.db
.venv/bin/bot-league tick   --league league.db              # un jour
.venv/bin/bot-league tick   --league league.db --days 7     # sept jours d'un coup
.venv/bin/bot-league tick   --league league.db --until 2025-12-31
.venv/bin/bot-league status --league league.db
.venv/bin/bot-league report --league league.db --out reports
```

Le tick est **quotidien** :

- règle les matchs du jour dans les totaux de la semaine ;
- appelle `update_model` sur chaque bot (timeout 10 min, workspace dédié) ;
- fait tourner les bots (3 tours/jour, 5 le lundi) ;
- le lundi, clôt la semaine précédente, applique les transactions en attente,
  recalcule le classement et fige le lineup de la nouvelle semaine.

Chaque tick sauve l'état complet dans SQLite (`league.db`) et journalise dans
`actions_log`. `--days`/`--until` chargent les données une seule fois : une saison
complète se rejoue en moins d'une seconde.

L'ingestion des matchs NHL est externe au moteur. En production :

```bash
.venv/bin/bot-league tick --league league.db \
  --ingest "hockey-data sync-games --season 2025-26 --from 2025-11-01 --to 2025-11-01"
```

`--ingest` exécute la commande avant de recharger les données ; bot-league reste
agnostique de la source.

### Saison en mémoire (raccourci)

```bash
.venv/bin/bot-league simulate \
  --season 2025-26 --prior 2024-25 \
  --teams alpha,beta,gamma,delta,epsilon,zeta \
  --weeks 20 --seed 42 \
  --out reports
```

Le rapport est écrit dans `reports/index.html`, les données brutes dans
`reports/results.json`. Même seed et mêmes bots ⇒ même classement, que ce soit via
`simulate` ou via `init`/`draft`/`tick`.

Par défaut, la base est lue dans `data/hockey.db` (celle que dépose
`fetch-data`), puis dans `../hockey-data/data/hockey.db` pour un checkout de
développement. Override : `--db` ou `$HOCKEY_DB`.

## Isolation des bots

```bash
bot-league tick --league league.db --runner subprocess
```

- `inprocess` (défaut) : appel direct + timeout `SIGALRM`. Rapide.
- `subprocess` : chaque appel dans un processus séparé (spawn), timeout, état du bot
  synchronisé. Un bot qui plante ou boucle ne tue pas le moteur. Plus lent
  (~20 s pour une semaine simulée).

Le reste des chantiers (draft live, automatisation, multi-saison) est dans `TODO.md`.

## Éligibilité des joueurs

Draft et lineup utilisent les positions **multi de Yahoo** (`C/LW/RW`), avec repli sur les
rosters NHL (`api_rosters`) puis la position NHL primaire. Les positions sont chargées une
fois (stables en saison).

## Blessures et IR

Les statuts viennent de `player_availability` (ESPN) :

```bash
hockey-data injuries
```

- `load_players` mappe `ir` / `dtd` / `out` dans `PlayerInfo.status` ;
- `Engine.refresh_statuses()` rafraîchit les statuts à chaque tick ;
- un joueur `ir` ajouté depuis les FA va directement sur un slot **IR** ;
- pas d'auto-IR : le bot gère explicitement :
  - `PlaceOnIR(player)` pour placer un blessé sur IR ;
  - `ActivateFromIR(player, drop=None)` pour en sortir un joueur rétabli, avec `drop`
    optionnel pour libérer un slot non-IR dans la même action.

Override manuel prioritaire (jamais écrasé par `hockey-data injuries`) :

```bash
hockey-data availability --player-id 8478402 --status ir
hockey-data availability --player-id 8478402 --clear
```

Il va dans `player_availability_override` ; `load_availability` fusionne ESPN puis les
overrides.

Le viewer affiche un badge `IR` / `DTD` / `OUT` avec la note ou la date de retour.

### Blessures historiques (replays)

Wayback conserve ~134 snapshots d'`espn.com/nhl/injuries` sur 2025-26. On reconstruit des
intervalles `player_availability_history` (statut approximatif entre deux snapshots,
espacés d'environ une semaine) :

```bash
hockey-data availability-history --season 2025-26 --cache data/wayback
bot-league configure --league league.db --availability history
```

- `current` (défaut) : statuts ESPN du jour ;
- `history` : statuts lus dans `player_availability_history` à la date du tick.

`hockey-data injuries` enregistre en plus un **snapshot quotidien**
(`source='daily'`, ESPN + overrides fusionnés). Les saisons futures sont donc rejouables
sans passer par Wayback.

Le moteur passe les statuts du roster dans `ctx.statuses`, et le bot place/active l'IR
en conséquence.

## Viewer web

```bash
.venv/bin/bot-league serve --league league.db --port 8000
# http://127.0.0.1:8000
```

Serveur read-only (stdlib, aucune dépendance) qui lit `league.db` à chaque requête :

Navigation principale : **Classement**, **Managers**, **Joueurs**, **Journal**.

- `/` : classement des managers (record, points pour) + matchups de la semaine, chaque
  manager ouvrant sa page à la semaine courante ;
- `/managers?team=<id>` : page manager. Liste déroulante des managers et sélecteur de
  période. Par défaut, totaux de la saison du roster actif ; une semaine affiche son
  lineup et son total, avec sélecteur de jour (`&week=N&day=YYYY-MM-DD`) ;
- `/players` : tous les joueurs (headshot, équipe-position, dernier match, propriétaire,
  stats cumulées), avec filtre par nom ;
- `/log` : journal des actions avec statut (accepté/refusé/en attente).

Pages secondaires (hors navigation) : `/week/<n>`, `/day/<date>`, `/team/<id>`,
`/trades`.

Aucune écriture, aucun endpoint d'action. Recharge la page pour voir le dernier tick.

### Export statique (sans `serve`)

Pour servir le viewer depuis un hébergeur statique sans Python (petit VPS,
nginx, mutualisé), exporter les pages en fichiers HTML/JSON à liens relatifs :

```bash
.venv/bin/bot-league export-static --league league.db --out site
# écrit index.html, draft/index.html, draft/draft.json, players/, log/,
# trades/, week/<n>/, day/<date>/, team/<id>/, managers/<équipe>/...
```

Pendant le draft, une boucle peut ne régénérer que la page et le JSON du draft
quand `league.db` change (à lancer dans un service à côté du draft) :

```bash
.venv/bin/bot-league export-static --league league.db --out site \
  --draft-only --interval 2
```

Le site peut ensuite être copié/synchronisé sur le serveur web (`rsync -az
--delete site/ user@host:/path/`). Les liens sont relatifs : il fonctionne à la
racine du domaine comme dans un sous-dossier.

Les positions du roster viennent de `yahoo_players` (joueurs disponibles **et** repêchés,
scrape `status=T` / `status=A`) quand le joueur y figure, sinon des rosters NHL
(repli `F` -> `C/LW/RW`). Pour rafraîchir les positions disponibles :

```bash
hockey-data yahoo-positions --league-id <league>   # nécessite la session Yahoo
# puis relancer `bot-league serve`
```

## Historique et vérification

Les lineups figés de chaque semaine sont persistés (table `lineups`). Combinés aux
stats brutes, ils permettent de reconstruire n'importe quel box score passé :

```bash
.venv/bin/bot-league verify --league league.db
# OK — 112 scores recalculés depuis les lineups, aucun écart
```

`verify` rejoue le scoring semaine par semaine (mêmes poids, même minimum de gardiens)
et compare au résultat réglé. C'est aussi la base du viewer `/week` et `/day`.

## Bot de référence

`bot_league/bots/naive.py` classe les joueurs selon leurs points fantasy bruts
**de la saison en cours jusqu'à la date** (dès 5 matchs joués), avec repli sur la saison
précédente. Le lundi, avant le `set_lineup`, il :

- ajoute l'agent libre le mieux classé s'il dépasse de plus de 10 points son pire joueur
  de banc (et dépose ce dernier) ;
- sinon, propose un échange banc-pour-banc avec une autre équipe.

Il accepte tout échange, volontairement sans évaluer la valeur. Le **mercredi**, il tente
un échange titulaire-titulaire de même position : la transaction passe en
`accepted_pending` et s'applique au rollover du lundi suivant. Il sert de baseline et de
contrôle.

## Écrire un bot

Un bot est une classe avec :

```python
class MyBot:
    def manifest(self) -> Manifest: ...
    def update_model(self, ctx: ModelUpdateContext) -> None: ...
    def set_draft_board(self, ctx: DraftContext) -> list[int]: ...
    def make_pick(self, ctx: DraftContext) -> DraftPick: ...
    def take_turn(self, ctx: TurnContext) -> Action: ...
    def respond_trade(self, ctx: TradeContext) -> RespondTrade: ...
    def set_lineup(self, ctx: LineupContext) -> SetLineup: ...
```

Charger un bot externe :

```bash
.venv/bin/bot-league simulate --bots mon_paquet.mon_module:MonBot
```

Plusieurs bots séparés par des virgules sont distribués aux équipes dans l'ordre.

## Configurer les bots de la saison

La configuration est **persistée** dans `league.db` et réutilisée à chaque `draft`/`tick` :

```bash
# à l'initialisation
.venv/bin/bot-league init --league league.db \
  --bots "alpha=mon_paquet:MonBot,beta=autre_paquet:Bot2,gamma=...,delta=...,epsilon=...,zeta=..."

# ou plus tard, pour toute la suite de la saison
.venv/bin/bot-league configure --league league.db --bots "alpha=...,beta=...,gamma=...,delta=...,epsilon=...,zeta=..."
```

Formats acceptés : `alpha=module:Classe,...` ou `module:Classe,...` (ordre des équipes).
`status` et la page `/team/<id>` affichent le bot de chaque équipe.

Un `--bots` passé à `tick` **surcharge** la config pour cette exécution seulement
(utile pour tester un bot). Sans `--bots`, la config persistée s'applique.

## Tests

```bash
.venv/bin/pytest -q
```
