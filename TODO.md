# TODO

## Draft live (soirée de lancement)
- [ ] Mode draft en direct : les managers sont connectés, un pick à la fois, shot
      clock visible.
- [ ] Board de préférences par bot ; auto-pick au timeout.
- [ ] Interface web de draft (salle d'attente, pick courant, timer, historique).
- [ ] Persister l'ordre du draft et les boards pour le replay.

## Suspendu
- [ ] `update_model` en parallèle (dépend du serveur).

## Non adressé (repéré, pas encore planifié)
- [ ] **Limites ressources du `SubprocessRunner`** : timeout seulement ; pas de
      `RLIMIT_AS`/CPU. Un bot peut consommer toute la mémoire de l'hôte.
- [ ] **Erreurs de bot dans le journal** : la traceback part sur stderr, mais le
      viewer ne montre qu'un statut `pass`/`rejected`. Ajouter un événement `bot_error`.
- [ ] **Replay d'actions enregistrées** : `verify` recalcule les scores, `simulate`
      rejoue les bots en direct ; pas de commande qui ré-applique le journal
      `actions_log` pour un audit strict.
- [ ] **Overrides manuels datés** : `player_availability_override` ne s'applique
      qu'à la source `current`, pas aux replays `history`.
- [ ] **Bots sous-process** : un bot doit être constructible sans argument
      (`module:Classe`). À documenter/valider ; sinon repli in-process silencieux.

## Plus tard
- [ ] Assignations AHL / statut `inactive` (Pro Sports Transactions via Playwright) :
      utile pour l'évaluation des joueurs (distinguer blessure, scratch, AHL), pas
      critique pour les pickups car ces joueurs sont rarement disponibles.
- [ ] Automatisation live : cron ingest NHL + `hockey-data injuries` + `tick`.
- [ ] Multi-saison : rollover, ordre de draft inversé, keepers.
- [ ] Viewer : recharger les statuts sans redémarrer `serve`.
- [ ] Réaligner `bot-league-spec.md` sur l'implémentation (draft, update_model).
