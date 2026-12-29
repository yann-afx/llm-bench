# llm-bench

*[English](README.md) · Français*

Banc de comparaison de modèles locaux pour le développement web, sur une machine
à 12 Go de VRAM (testé sur une RTX 3060 12 Go). Il répond à une question : **quel modèle tient quel rôle**, mesures
à l'appui. Il peut aussi servir de mesure avant/après pour un fine-tuning.

Python 3.11+ sans dépendance. Le banc parle à n'importe quelle API compatible
OpenAI (llama-server, llama-swap, Ollama, LM Studio, vLLM).

![Le tableau de bord pendant un run : file d'attente, terminal, courbes de la machine, progression et sortie du modèle en direct](docs/images/dashboard-run.png)

*Le tableau de bord pendant un run des tâches publiques (gpt-oss-20b, RTX 3060). À gauche
la file d'attente et, dessous, le terminal, où votre agent IA de code peut travailler à côté
de la file (ici `tools/status.py`) ; à droite les courbes de la machine, la progression et ce
que le modèle écrit, en direct.*

## Avec votre agent IA

Le banc est fait pour être piloté par un agent IA de code (Claude Code, Codex, Aider,
Cursor…) ouvert dans ce dossier, par exemple dans le terminal du tableau de bord, où vous
le voyez travailler à côté de la file : [AGENTS.md](AGENTS.md) lui explique le banc et ses
règles.
Donnez-lui ensuite le prompt de la mission :

| Mission | Guide | Prompt pour l'agent |
|---|---|---|
| Cadrer un test et choisir les modèles adaptés à son matériel | [framing.fr.md](docs/framing.fr.md) | [framing-prompt.md](docs/framing-prompt.md) |
| Bâtir un terrain privé à partir d'un de ses projets | [terrain.fr.md](docs/terrain.fr.md) | [terrain-prompt.md](docs/terrain-prompt.md) |
| Lancer une comparaison et en analyser les résultats | – | [campaign-prompt.md](docs/campaign-prompt.md) |
| Suivre ses moteurs, modèles et outils, et essayer ce qui change | [watch.fr.md](docs/watch.fr.md) | [AGENTS.md](AGENTS.md), « Tool watch » |

L'agent pilote le tableau de bord par des fichiers : [docs/dashboard-api.md](docs/dashboard-api.md)
(déposer, annuler, mettre en pause, lire l'état et les journaux, rendre compte de sa progression).
Il analyse les runs avec `tools/batch-summary.py` et `tools/runs-history.py`, et modifie la
configuration des moteurs entre deux runs avec `tools/llama-swap-entry.py`.

D'une session à l'autre, vous et votre agent tenez un carnet (`notebook/`) : `./bench.py notebook` crée
`notebook/HANDOFF.md` (où on en est, prochaines étapes) et `notebook/decisions.md` (décisions et
règles, avec leur raison), à partir des modèles de [docs/notebook/](docs/notebook/README.md).
Le dossier n'est pas publié ; l'agent le lit en début de session et propose sa mise à jour à
la fin.

## Ce qui est mesuré

Chaque tâche demande d'écrire ou de modifier **un seul fichier**, comme une étape
du plan. Le banc applique la réponse dans une copie jetable du terrain, lance les
vérifications, et en cas d'échec renvoie les erreurs au modèle (deux corrections
par défaut).

| Famille | Terrain | Mode | Tâches |
|---|---|---|---|
| `php-edit` | faux projet legacy, framework maison | blocs recherche/remplacement | 4 |
| `php-create` | Symfony 7.4 neuf | fichier entier | 3 |
| `front` | JS nu, jQuery, Vue 3, Gutenberg, Twig + Bootstrap 5 | les deux | 5 |

Par modèle et par famille, le rapport donne : réussite du premier coup, réussite
finale, nombre de tentatives, part des blocs appliqués à l'identique, vitesse de
génération et de lecture du prompt, pics de VRAM et de RAM, temps moyen.

Chaque tâche a une **vérification cachée** qui teste le comportement réel. En cas
d'échec, le modèle reçoit ce qu'un développeur aurait dans la vraie vie : ce qui ne marche
toujours pas (les lignes `FAIL:` du contrôle, comme un utilisateur le signalerait) et les
erreurs PHP du code du projet. Il ne voit jamais le contrôle lui-même.

## Installation

Préparer d'abord la machine (pilote NVIDIA, CUDA, llama.cpp, llama-swap, modèles, et
gpu-unlock en option) : [docs/setup.fr.md](docs/setup.fr.md) ([English](docs/setup.md)).
Puis les terrains des tâches :

```bash
# Terrain front
(cd fixtures/front && npm install)

# Terrain Symfony (Composer requis)
fixtures/symfony-skel/setup.sh

# Le terrain legacy ne demande que PHP et pdo_sqlite.
# PHPStan global facultatif : s'il est dans le PATH, il devient un gate du terrain legacy
# (configuré par fixtures/legacy-maison/phpstan.neon, le projet n'ayant pas d'autoload).
composer global require phpstan/phpstan

./bench.py selftest
```

`selftest` valide le banc lui-même, sans modèle : chaque terrain intact doit
échouer aux vérifications, chaque solution de référence doit les passer.
**À lancer après toute modification d'une tâche.**

## Utilisation

```bash
./bench.py list
./bench.py run --model executor-7b                    # tout le banc
./bench.py run --model executor-7b --family php-edit  # une famille
./bench.py run --model executor-7b --runs 3           # 3 passes, graines 1 à 3
./bench.py report                                      # results/report.md
```

`--model` est le nom du modèle tel que llama-swap l'expose ; `--base-url` vaut
`http://localhost:8080/v1` par défaut. Douze tâches en une passe, c'est peu :
un écart d'une tâche entre deux modèles ne veut rien dire. Utiliser `--runs 3`
au minimum avant de conclure, en sachant qu'à la température par défaut (0,15)
les passes se répètent presque à l'identique : elles confirment la stabilité,
elles n'agrandissent pas l'échantillon.

Chaque `run` écrit un fichier dans `results/<modèle>/`, et `report` lit tous les
fichiers de `results/`. Un run interrompu laisse un fichier partiel : le reprendre
avec `./bench.py run … --resume results/<modèle>/<fichier>.jsonl` (mêmes options ;
les tâches déjà enregistrées sont sautées), ou le supprimer avant de relancer, sinon
ses tâches comptent double. Dans le tableau : p met un run en pause après la tâche en
cours, r le reprend. Chaque tentative enregistre la réponse du modèle (`answer`), sa réflexion
(`reasoning` ; vide pour un modèle lancé sans réflexion) et la sortie
des gates en échec (`gate_output`), pour analyser les échecs.

Le tableau « Failure causes » (causes d'échec) donne le parcours de chaque échec, tentative par
tentative (`behaviour → format → format`) : le motif retenu est celui de la
dernière tentative, et un échec « format » cache souvent un blocage antérieur sur une
vérification (signalé sous le tableau).

Deux options changent le protocole. Leurs résultats apparaissent comme une
configuration à part (`qwen35-9b +recall +handoff`), jamais mêlés aux autres :

- `--recall` : chaque relance d'une tâche en blocs redonne le fichier d'origine, et
  cite le début des parties SEARCH introuvables ;
- `--handoff` : un modèle bloqué rédige un bloc `BLOQUÉ` (objectif, tentatives,
  erreur, hypothèse, manque, question) destiné au planificateur. Il peut le faire de
  lui-même ; le banc le lui demande aussi, à la place de la dernière relance, quand la
  même vérification échoue deux fois de suite, que le format est raté deux fois de
  suite ou que la réponse est coupée. Même nombre d'appels qu'un run normal.
  `./bench.py handoffs` relit les blocs, et `report` ajoute un tableau de calibration
  (échecs signalés, spontanés, silencieux, blocs complets).

### Serveur de modèles

`llama-swap.yaml` décrit les modèles du banc. Le tableau de bord (ci-dessous) le
démarre et l'arrête lui-même. Sans le tableau, le lancer dans un terminal à part
pendant les runs (127.0.0.1 : pas joignable depuis le réseau local) :

```bash
llama-swap --config ~/llm-bench/llama-swap.yaml --listen 127.0.0.1:8080
```

Les modèles à raisonnement se règlent dans ce fichier : `--reasoning-budget 0`
coupe la réflexion des Qwen, `--chat-template-kwargs '{"reasoning_effort": "low"}'`
réduit celle de gpt-oss (qui ne peut pas la couper). Un modèle qui réfléchit
consomme ses tokens de réponse : prévoir `--max-tokens 8192` au `run`.

Pour un modèle MoE, `--n-cpu-moe` fixe le nombre de couches d'experts gardées en RAM ;
les versions récentes de llama-server le choisissent elles-mêmes avec `--fit on`.

Pour des mesures de VRAM propres, couper le bureau pendant un run :
`sudo systemctl isolate multi-user.target`.

### Tableau de bord

```bash
sudo apt install python3-textual python3-pyte   # une fois
./dashboard.py
```

À gauche, la liste des travaux et, dessous, un terminal : un vrai shell, où l'on peut
lancer une session Claude Code (ou un autre agent) qui pilote le banc sous vos yeux. La
session survit à la fermeture du tableau : on la retrouve en le rouvrant. F1 passe le
clavier du terminal à la liste et inversement ; F10 (ou Maj+F1) met le terminal en plein
écran, et l'y remet à sa place ; les touches F restent celles du tableau.
On dépose les travaux depuis le terminal avec `tools/submit.py "<commande>"` (ex.
`tools/submit.py "./bench.py run --profile full --model qwen35-9b"`) : une commande
lancée directement dans le terminal ne passe pas par la file. Les commandes qui
contiennent `--model` passent par une file d'attente GPU (une à la fois) ; les autres
partent tout de suite. À droite : llama-swap et le modèle chargé, courbes GPU / VRAM / RAM / CPU /
tokens/s / température, progression du travail sélectionné, et en onglets la sortie du
modèle en direct (F5), le journal du travail (F6) et celui de llama-swap (F7).
Plusieurs commandes données à un même `tools/submit.py` forment un lot : elles
s'exécutent dans l'ordre, chacune après la réussite de la précédente (le reste est annulé
au premier échec).
F4 / Maj+F4 changent de thème (mémorisé ; « lavande », « papier » et « brume » sont des
thèmes clairs doux propres au banc), F8 ouvre le journal dans `less` (sélection à
la souris, q pour revenir), F9 le copie (xclip). Dans la liste : x arrête, p met en pause, r reprend, Suppr retire,
Entrée écrit la commande du travail dans le terminal, prête à être redéposée ; F2 relance llama-swap, F3 décharge le modèle, Ctrl+B change la disposition, Ctrl+T le tri,
Ctrl+Q quitte (arrête les travaux et llama-swap). La liste reprend les 50 derniers travaux des
sessions précédentes, pour relire leur journal. État et journaux : `.dashboard/`.

![Disposition « table » (Ctrl+B) : une ligne par travail, avec début, durée, avancement, modèle et résultat](docs/images/dashboard-list.png)

*Disposition « table » (Ctrl+B) : une ligne par travail, avec son avancement et son
résultat, le terminal en bande sous la liste (F10 : plein écran), et la description du run
en cours (F12).*

## Ajouter une tâche

1. `tasks/<famille>/<id>.toml` : terrain, mode (`whole`, `blocks`, ou `files` pour une tâche aveugle : voir docs/terrain.fr.md), fichier
   cible, fichiers de contexte, consigne, gates. En mode `whole`, le contenu actuel
   de la cible n'est pas montré au modèle : pour réécrire un fichier existant,
   l'ajouter aussi à `context`.
2. `checks/<id>.php` ou `.mjs` : la vérification cachée, lancée avec le bac à
   sable comme dossier courant. Code de sortie 0 = réussite.
3. `solutions/<id>.txt` : une réponse correcte, au format attendu du modèle.
4. `./bench.py selftest --task <id>`.

Un gate peut porter `requires = ["binaire"]` (ignoré si l'outil manque) et
`feedback = false` (le modèle ne reçoit que ses lignes `FAIL: ...` et les erreurs PHP du code du projet).

Une tâche peut déclarer `prerequisites = ["autre-tache"]` : la solution de référence de ces
tâches est appliquée au bac à sable avant de commencer. Utile quand une correction en
suppose une autre, dans un autre fichier.

Pour brancher un vrai projet comme terrain : un dossier dans `fixtures/` avec un
`fixture.toml` (`root`, `link`, `ready`, gates par défaut), sur le modèle des
trois existants. Pour le garder privé, voir [docs/terrain.fr.md](docs/terrain.fr.md).

## Règles à respecter

- **Aucune tâche ni solution du banc dans un jeu d'entraînement.** Sinon la mesure
  avant/après LoRA ne vaut plus rien.
- Ne pas retoucher une tâche après avoir commencé à comparer des modèles dessus :
  en ajouter une nouvelle.

## Limites connues

- Le banc mesure le rôle d'**exécuteur** (une étape, un fichier). Le rôle de
  planificateur n'est pas encore couvert : il faut d'abord le schéma du plan.
- Bootstrap n'a pas de vérification automatique digne de ce nom : la tâche Twig
  cherche seulement des reliquats de la version 4.
- Les temps incluent le chargement du modèle par llama-swap sur la première
  tâche d'un run.

## Licence

MIT (voir [LICENSE](LICENSE)). Les modèles, moteurs et outils cités gardent leurs propres licences.
