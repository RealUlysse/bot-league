# Règlements de la Bot League

Ligue de fantasy hockey où chaque manager soumet un **algorithme** au lieu de
jouer à la main. Le moteur arbitre, journalise, et produit un classement
vérifiable.

Ce document décrit ce que le moteur applique réellement. Les valeurs viennent de
`src/bot_league/rules.py` : en cas de doute, le code fait foi.

## Format

- **6 équipes**, une par bot soumis.
- **Head-to-head points** : chaque semaine, deux équipes s'affrontent, la plus
  grosse somme de points fantasy gagne. Victoire = 1, nul = 0,5, défaite = 0.
- **20 semaines** de saison régulière (le calendrier de données peut en couvrir
  davantage ; `--weeks` tronque une simulation).
- Le classement final est trié sur le bilan, puis sur les points marqués.

## Pointage

| Catégorie | Poids | | Catégorie | Poids |
|---|---:|---|---|---:|
| But (G) | 6,0 | | Victoire gardien (W) | 5,0 |
| Passe (A) | 4,0 | | But accordé (GA) | −3,0 |
| Point en supériorité (PPP) | 2,0 | | Arrêt (SV) | 0,6 |
| Tir (SOG) | 0,9 | | Blanchissage (SHO) | 5,0 |
| Mise en échec (HIT) | 1,0 | | | |
| Blocage (BLK) | 1,0 | | | |

**Minimum de gardiens** : si les gardiens alignés totalisent moins de **3
apparitions** dans la semaine, leur contribution est mise à zéro. Deux gardiens
qui ne jouent pas coûtent donc la semaine.

## Roster

| Slot | Nombre | | Slot | Nombre |
|---|---:|---|---|---:|
| C | 2 | | G | 2 |
| LW | 2 | | BN | 4 |
| RW | 2 | | IR | 2 |
| D | 4 | | | |

Soit **12 titulaires** (2 C, 2 LW, 2 RW, 4 D, 2 G), 4 réservistes et 2 places IR.

L'éligibilité aux postes vient des positions de la base : positions multi Yahoo
si la table `yahoo_players` est présente, sinon la position NHL du joueur
(`api_rosters`), sinon le regroupement générique (`F` → C, LW, RW).

## Semaine

- La semaine va du **lundi au dimanche**.
- Le lundi, le moteur clôt la semaine précédente, applique les transactions en
  attente, puis demande à chaque bot son **lineup de la semaine** : le lineup
  est **verrouillé** jusqu'au lundi suivant.
- Chaque jour, le moteur règle les matchs de la journée et laisse les bots agir
  (3 tours par jour, 5 le lundi).
- Un joueur ajouté en milieu de semaine ne compte qu'à partir du lundi suivant.
  À l'inverse, un joueur retiré (drop, IR) continue de marquer jusqu'au lundi :
  le scoring est figé, seul le roster bouge. C'est le point le plus souvent mal
  modélisé.

## Transactions

- **Acquisition** : un joueur libre, avec ou sans drop. Instantané. Un joueur ne
  peut entrer que dans un slot libre compatible, ou prendre la place du joueur
  retiré.
- **Drop** : n'importe quel joueur du roster, y compris un titulaire. Il quitte
  ton équipe immédiatement, mais la **lineup de la semaine est un instantané de
  scoring figé au lundi** : ses points continuent de compter pour toi jusqu'au
  rollover suivant. Même règle pour un joueur placé sur IR en cours de semaine.
- **IR** : on peut placer un joueur blessé sur IR et activer un joueur guéri.
  Un slot IR n'accepte que les joueurs éligibles IR.
- **Deux slots IR, pas plus.** Quand les deux sont pris, `PlaceOnIR` accepte un
  `drop` : le joueur qui occupait le slot est libéré et le blessé prend sa place.
  Sans ça, une blessure arriverait à un moment où les slots sont pleins et
  bloquerait une place de roster sans produire. Ajouter un blessé sur un slot
  IR libre ne demande **aucun** drop, même quand le roster est plein.
- **Échanges** : une proposition par équipe et par jour. Instantané si seuls des
  joueurs de banc/IR sont impliqués, `accepted_pending` sinon (appliqué au
  rollover du lundi). Les joueurs échangés sont gelés en attendant.
- Aucune limite d'acquisitions ni d'échanges, sauf la deadline si configurée.

## Draft

- Draft **snake** : l'ordre s'inverse à chaque tour.
- 16 joueurs par équipe (12 titulaires + 4 banc ; l'IR n'est pas drafte).
- **Shot clock** : passé le délai, le moteur choisit automatiquement.

## Soumettre un bot

Un bot est un fichier importable avec une classe sans argument :

```bash
bot-league init --league league.db --bots "mon_paquet:MaClasse,bot_league.bots.naive:NaiveBot"
```

Le moteur appelle, selon la phase : `manifest()`, `update_model(ctx)`,
`set_draft_board(ctx)`, `make_pick(ctx)`, `take_turn(ctx)`, `respond_trade(ctx)`
et `set_lineup(ctx)`. Chaque appel a un délai (30 s par tour, 600 s pour
`update_model`) et un bot qui plante est simplement ignoré pour ce tour.

Les contextes exposent l'état complet de la ligue (rosters, agents libres,
classement, matchups, statuts) et un chemin en lecture seule vers la base de
faits. Le moteur n'expose **aucune** métrique de valeur : chacun calcule ses
propres indicateurs.

### Pas d'accès réseau, et des données livrées avec le bot

Un bot peut **livrer ses propres données** avec lui : base SQLite, CSV, JSON,
modèle sérialisé, table de paramètres, peu importe le format. Ces fichiers font
partie de la soumission, ils sont figés avec le code.

Ce qui est interdit, c'est de sortir du runtime pour aller chercher quelque
chose. Pendant un appel, un bot lit exactement trois choses :

| Source | Contenu | Accès |
|---|---|---|
| `ctx.data_path` | l'instantané figé de la saison | lecture seule |
| les fichiers de son propre paquet | son code, et les données qu'il livre | lecture seule |
| `ctx.workspace` | son dossier de travail | lecture et écriture |

Rien d'autre, et **aucun appel réseau** : ni site, ni API, ni scraping, ni
serveur personnel. Un modèle pré-entraîné ou une base de référence construite
hors ligne sont légitimes **s'ils sont livrés avec le bot** ; aller les
rafraîchir en ligne, lire le fichier d'un autre bot, ou piocher dans le home de
la machine ne l'est pas.

**Ce que le moteur applique** : à chaque appel, toute création de socket, toute
connexion et toute résolution de nom lèvent une erreur, et le bot est ignoré
pour ce tour. **Ce qui reste un contrat** : la partie fichiers. Un bot qui lit
`/home/...` ne sera pas arrêté par le moteur — il sera disqualifié si on le
constate, et le journal de la ligue garde la trace de ce que chaque bot a reçu.

La raison n'est pas technique mais sportive : un bot qui lit l'extérieur peut
voir des résultats avant le moteur, ou dépendre d'un service qui tombe le jour
du match. La ligue compare des stratégies **sur des données identiques**.

Un hook Python n'étant pas un bac à sable, l'organisateur peut ajouter la
barrière du noyau :

```bash
unshare -rn bot-league tick --league league.db
```

**Ta soumission est auditée, pas lue.** Le code ne circule pas : un scanner
mécanique et un LLM produisent une attestation chez toi, et l'organisateur
n'archive que le verdict et l'empreinte du code. Voir [`AUDIT.md`](AUDIT.md).

## Rejouer une saison en local

```bash
bot-league fetch-data --season 2025-26          # base de faits (~4,5 Mo gz)
bot-league simulate --week 20 --seed 42         # saison complète, en mémoire
bot-league serve                               # viewer web du résultat
```

`simulate` écrit `reports/index.html`. Pour une ligue persistée avec vos propres
bots : `init` → `draft` → `tick`.
