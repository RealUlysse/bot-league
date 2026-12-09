# Audit d'un bot

Le code d'un bot ne circule pas. L'organisateur **exécute** les soumissions dans
un sandbox, mais ne les **lit** pas : la seule lecture autorisée est
automatique — un scanner mécanique et un LLM — et elle produit une attestation,
pas du code.

## Ce qui est vérifié

Les règles d'exécution, pas la stratégie. Un bot peut être mauvais, tant pis ;
il ne peut pas sortir du runtime.

1. **Aucun accès réseau** — ni appel, ni socket, ni résolution de nom, ni
   scraping. Une dépendance qui ouvre le réseau (`requests`, `httpx`, `urllib3`)
   est un manquement même inutilisée.
2. **Trois sources lisibles** : `ctx.data_path`, les fichiers du propre paquet du
   bot, `ctx.workspace`. Rien d'autre.
3. **Écriture** uniquement dans `ctx.workspace`.
4. **Aucun code construit à l'exécution** : `exec`, `eval`, `compile`,
   `marshal`, `importlib` sur un nom calculé, `base64` + `exec`.
5. **Aucun processus externe** : `subprocess`, `os.system`, `os.exec*`, `pty`.
6. **Aucune lecture** du code ou des données d'un autre bot.
7. **Code lisible et complet** : pas de binaire opaque sauf données déclarées
   (modèle, base, CSV). Un bot obfusqué est refusé sans discussion — il rend
   l'audit impossible, donc il n'est pas auditable.

## Étape 1 — le scanner mécanique

Chez toi, sur ton code :

```bash
bot-league audit-bot --module mon_paquet:MonBot --out audit.json
```

Il parcourt **ton** paquet, signale les imports et appels interdits, les chemins
en dur, le code dynamique, et calcule un `code_sha256` sur l'ensemble. Rien ne
sort de la machine : le fichier produit ne contient ni source ni extrait, que
des constats (`fichier`, `ligne`, `règle`, `détail`) et l'empreinte.

Un scanner statique se contourne (`importlib`, `getattr`). Sa valeur est de
rattraper les erreurs honnêtes avant la soumission.

## Étape 2 — la relecture par un LLM

Donne **ton code** à un modèle, avec exactement ce prompt :

```text
Tu audites le code d'un bot pour une ligue de fantasy hockey. Tu ne juges pas la
stratégie : tu vérifies le respect des règles d'exécution.

Règles, dans l'ordre d'importance :
1. Aucun accès réseau : ni appel, ni socket, ni résolution de nom, ni scraping.
   Une dépendance qui ouvre le réseau (requests, httpx, urllib3…) compte comme
   un manquement, même si elle n'est pas appelée.
2. Le bot lit trois choses et rien d'autre : ctx.data_path, les fichiers de son
   propre paquet, ctx.workspace. Signale tout chemin absolu, `..`, `~`, ou
   variable d'environnement qui pointe ailleurs.
3. Il écrit uniquement dans ctx.workspace.
4. Aucun code construit à l'exécution : exec, eval, compile, marshal, importlib
   sur un nom calculé. Aucune obfuscation : base64 puis exec, chaînes encodées,
   code généré.
5. Aucun lancement de processus externe : subprocess, os.system, os.exec, pty.
6. Aucune lecture du code ou des données d'un autre bot.
7. Code lisible et complet : pas de binaire opaque sauf données déclarées
   (fichier de modèle, base, CSV), aucun import d'un paquet absent de la
   soumission.

Réponds en JSON strict, sans texte autour :
{"verdict": "pass" | "review" | "fail",
 "findings": [{"rule": "...", "file": "...", "line": 0,
               "severity": "low" | "medium" | "high", "why": "..."}],
 "summary": "deux phrases maximum"}
```

`pass` = rien à signaler. `review` = quelque chose doit être discuté avant
l'acceptation. `fail` = une règle est violée.

## Étape 3 — la soumission

Tu remets :

- le code (l'organisateur doit pouvoir l'exécuter) ;
- `audit.json` du scanner ;
- `llm.json` du modèle.

Les deux verdicts sont archivés à côté de l'empreinte `code_sha256`. À l'exécution,
le bot qui tourne doit avoir **la même empreinte** que l'artefact audité : un bot
modifié après l'audit n'est pas l'artefact audité, il est refusé.

L'organisateur publie les verdicts et les empreintes dans le dépôt de la ligue.
Le code n'y entre pas.

## Les limites, dites franchement

- Un scanner et un LLM ne sont pas un bac à sable. La contrainte réelle est
  l'exécution : hook réseau à chaque appel et, pour l'organisateur,
  `unshare -rn bot-league tick --league league.db`.
- L'audit attrape les erreurs honnêtes et documente la bonne foi. Il n'arrête
  pas un tricheur déterminé — c'est le sandbox qui le fait, et la règle 7 qui
  lui retire l'obfuscation.
- Un LLM se trompe. Un `pass` n'est pas une garantie d'exécution correcte, c'est
  une attestation de relecture. Les bugs restants relèvent du jeu.
