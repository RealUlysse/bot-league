# Soumettre un bot — run du 1er janvier 2027

Tu écris un algorithme, il joue à ta place : draft, pickups/drops, échanges,
lineup hebdo. Tout se passe sur le serveur de l'organisateur, en sous-process,
sans accès réseau. Ce fichier dit ce que tu reçois, comment tester chez toi et
comment rendre ta copie.

## Le run

| | |
|---|---|
| Draft | **1er janvier 2027** (en direct, 10–30 s par pick, vous regardez) |
| Saison jouée | saison NHL 2026-27, semaines **15 → 28** (4 janvier → 10 avril) |
| Équipes | 6 — toi et 5 autres |
| Règles | `RULES.md` : 2C/2LW/2RW/4D/2G + 4 ajusteurs + 2 IR, lineup verrouillée le lundi, minimum 3 apparitions de gardiens par semaine, 3 tours/jour (5 le lundi), pickups/drops/trades sans limite |
| Version du moteur | `bot-league` au commit `main` du dépôt |
| Date limite de soumission | **30 décembre 2026, 23 h 59 (Montréal)** |

Il n'y a qu'une différence entre ta machine et le serveur : le serveur tourne
sur **l'instantané des faits au 1er janvier 2027** (la saison 2026-27 jusqu'au
31 décembre, plus les saisons antérieures), en lecture seule, et ton bot est
lancé dans un sous-processus à chaque appel avec un dossier de travail propre.

## Ton contrat (en bref)

Une classe Python, **constructible sans argument** (`MonBot()`), optionnellement
une méthode par événement :

| Méthode | Quand | Délai max | Reçoit |
|---|---|---|---|
| `manifest() -> Manifest` | une fois | — | — |
| `warm_up(ctx)` | une fois, avant le premier pick | 600 s | `WarmUpContext` (phase `warm_up`, `workspace`) |
| `update_model(ctx)` | 1×/jour, avant les tours | 600 s | `ModelUpdateContext` (`workspace`) |
| `make_pick(ctx) -> DraftPick` | à chacun de tes 16 picks | 30 s | `DraftContext` (`available`, `round`, `pick_number`) |
| `set_lineup(ctx) -> SetLineup` | chaque lundi | 30 s | `LineupContext` (`week`) |
| `take_turn(ctx)` | 3×/jour, 5 le lundi | 30 s | `TurnContext` (`day`, `round`, `order`) → `Pass`, `Pickup`, `Drop`, `PlaceOnIR`, `ActivateFromIR`, `ProposeTrade` |
| `respond_trade(ctx) -> RespondTrade` | à chaque proposition reçue | 30 s | `TradeContext` (`offer`) |

Détail complet du contrat, des contextes, des actions et des pièges :
[`skills/make-a-bot/SKILL.md`](skills/make-a-bot/SKILL.md).

Ce que tu lis : `ctx.data_path` (base SQLite des faits, **lecture seule**, via
le `Snapshot` du SDK ou directement en SQL), tes propres fichiers, et
`ctx.workspace` (dossier persistant entre tes appels, où tu écris tes caches).
Rien d'autre. **Aucun réseau** : une socket ouverte et l'appel échoue — c'est la
règle, pas une panne.

## Tester chez toi

```bash
cd hockey-data && python3 -m venv .venv && .venv/bin/pip install -e .
cd ../bot-league && python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/bot-league fetch-data --season 2025-26 --out data/hockey.db

# 1. Le contrôle express : 10 jours simulés, temps par méthode, erreurs, classement.
.venv/bin/bot-league check-bot examples/starter_bot.py:StarterBot --db data/hockey.db

# 2. Une saison complète, ou les 14 dernières semaines (comme le 1er janvier).
.venv/bin/bot-league check-bot mon_bot.py:MonBot --db data/hockey.db --full
.venv/bin/bot-league check-bot mon_bot.py:MonBot --db data/hockey.db --start-week 15 --days 30

# 3. Une ligue persistée pour regarder le viewer web.
.venv/bin/bot-league init --league league.db --season 2025-26 --prior 2024-25 \
  --start-week 15 --teams a,b,c,d,e,f --bots "a=mon_bot:MonBot,b=bot_league.bots.naive:NaiveBot,c=bot_league.bots.naive:NaiveBot,d=bot_league.bots.naive:NaiveBot,e=bot_league.bots.naive:NaiveBot,f=bot_league.bots.naive:NaiveBot"
.venv/bin/bot-league draft --league league.db
.venv/bin/bot-league tick  --league league.db --days 21
.venv/bin/bot-league serve --league league.db           # http://localhost:8000
```

`examples/starter_bot.py` est un bot complet et commenté qui tourne tel quel :
copie-le comme point de départ. `bot_league/bots/naive.py` est le bot de
référence fourni avec le moteur — tu peux t'en inspirer aussi.

Pour tester avec le **calendrier réel** (2026-27, 14 semaines à partir de la
semaine 15), on fournira l'instantané 2026-27 avec le même `fetch-data` — d'ici
là, `--start-week 15` sur 2025-26 reproduit exactement les mêmes conditions
(14 semaines, 6 équipes).

## Ce que le serveur fait le jour J

- Ton code est installé dans le venv de la ligue, importé par `module:Classe`.
- Chaque appel tourne dans un **sous-processus** (`SubprocessRunner`) : pas de
  mémoire partagée entre deux appels, seul ton `ctx.workspace` persiste. Une
  exception ou un dépassement de délai = l'appel est ignoré pour ce tour (le
  moteur continue avec l'action par défaut), pas un crash.
- Le réseau est coupé (`unshare -rn`) et les accès sont limités à l'instantané
  des faits et à ton workspace.

## Ce que tu envoies

Un fichier Python (`mon_bot.py`) ou un dossier/zip (module + éventuelles
données, modèles, fichiers JSON) avec **le nom de la classe à utiliser**.

- pas de dépendance lourde non standard (`pydantic`, `numpy`/`pandas`/`scikit-learn`/`lightgbm` sont disponibles sur le serveur, comme dans `hockey-projection`) ;
- des durées raisonnables : un pick ou un tour doit répondre en < 30 s (typiquement < 1 s pour un bot correct) ; `warm_up` / `update_model` ont 600 s ;
- des caches entre appels dans `ctx.workspace` exclusivement.

Envoie par le canal habituel (lien de dépôt git ou archive) avant le 30
décembre 23 h 59, avec ton pseudo comme nom d'équipe. L'organisateur installe
et répond « OK » ; le 31 décembre, répétition générale à 10 s/pick, et le
1er janvier, c'est parti.

## Checklist avant d'envoyer

- [ ] `bot-league check-bot mon_bot.py:MonBot --db data/hockey.db` sort **OK** (0 erreur)
- [ ] la classe s'instancie sans argument
- [ ] `manifest()` donne un `name` unique
- [ ] testé sur 14 semaines (`--start-week 15`) avec au moins deux seeds
- [ ] aucune écriture hors de `ctx.workspace`, aucun accès réseau
- [ ] `make_pick` et `set_lineup` respectent les slots et positions (pas de slot actif vide)
