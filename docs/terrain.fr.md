# Bâtir un terrain à partir de son propre projet

*English version: [terrain.md](terrain.md). Pour le faire avec votre agent IA de code,
donnez-lui [terrain-prompt.md](terrain-prompt.md) (prompt en anglais, l'agent vous répondra
en français).*

Les tâches livrées avec le banc sont courtes et génériques. Les modèles qui comptent pour vous
sont ceux qui travaillent bien **sur votre code** : sa taille, ses conventions, son histoire.
Un terrain privé est une copie figée d'un de vos projets, avec des tâches tirées de ce qui
s'y est vraiment passé. Il reste sur votre machine : `terrains/` est ignoré par git.

## 0. Choisir ce qu'on veut explorer

Listez les types de travail à mesurer, par exemple :

| Domaine | Tâche type |
|---|---|
| Correction de bogue | un vrai bogue du projet, remis dans le code |
| Sécurité | un contrôle de droits manquant, une injection |
| Refactorisation | supprimer du code mort, extraire une fonction, sans changer le comportement |
| Fonctionnalité | un petit ajout que le projet a réellement reçu |
| Compatibilité | du code qui doit tourner sur une version plus ancienne ou plus récente du langage |
| Compréhension | où, dans le code, fait-on X ? (questions, sans modification) |

Visez 5 à 15 tâches, en mêlant des courtes (une fonction) et des longues (un gros fichier,
plusieurs fichiers à lire). Ce sont les longues qui départagent les modèles.

À défaut de projet à vous, partez des terrains livrés avec le banc (`fixtures/legacy-maison`,
`fixtures/symfony-skel`, `fixtures/front`) et ajoutez-y des tâches.

## 1. Figer une copie

```sh
./bench.py terrain new monprojet --from ~/code/monprojet --ignore node_modules --ignore vendor
```

La commande copie le projet dans `terrains/monprojet/fixtures/monprojet/app` (sans `.git`),
note d'où et de quand vient la copie, et crée les dossiers du terrain avec des exemples
commentés. La copie est figée : les tâches restent valables quand le vrai projet avance.

## 2. Le faire tourner seul

Chaque tâche travaille sur une copie jetable de `app/` : le projet doit y tourner sans votre
environnement réel :

- dépendances installées dans `app/` (ou un `setup.sh` qui les installe) ;
- une base jetable : un schéma et des données **fictives**, créés par les vérifications
  (SQLite, ou une base créée puis supprimée par la vérification) ;
- **ni secrets ni données personnelles** : remplacer clés, mots de passe, e-mails, données
  clients.

## 3. Vérifications du terrain

Dans `fixtures/monprojet/fixture.toml`, listez ce que toute modification doit passer : la
syntaxe (`php -l {target}`, `node --check {target}`, `python3 -m py_compile {target}`), et
les tests du projet s'il en a. S'il n'en a pas, écrivez des **tests de caractérisation** : un
script qui enregistre ce que renvoient aujourd'hui les pages ou fonctions principales, et
échoue si cela change. C'est ce qui attrape un modèle qui corrige le bogue en cassant autre
chose.

## 4. Les tâches

Les meilleures tâches viennent de l'histoire du projet : un bogue corrigé, une
refactorisation faite. Remettez le code d'avant, et la vraie correction devient la solution
de référence.

Pour chaque tâche :

1. `tasks/monprojet/<id>.toml` (partir de `TASK.toml.example`) : le fichier cible, les
   fichiers donnés en contexte, et la **consigne en anglais**, écrite comme à un collègue : ce
   qui ne va pas ou ce qui est voulu, pas comment le faire.
2. `checks/<id>.<ext>` : un script qui sort avec le code 0 quand la modification est juste. Il
   teste le **comportement** (appeler la fonction, charger la page, interroger la base), pas
   le texte du code, pour que toute solution correcte passe. Marquez-le `feedback = false`
   pour que le modèle ne voie pas le test : il ne doit pas pouvoir y ajuster sa réponse. Il
   ne reçoit que les lignes `FAIL: ...` et les erreurs PHP du code du projet ; écrivez donc
   chaque libellé `FAIL:` comme un utilisateur signalerait le problème (« FAIL:
   l'administrateur peut ouvrir la version »).
3. `solutions/<id>.txt` : la réponse de référence, au format que doit employer le modèle (le
   fichier entier dans un bloc de code pour `mode = "whole"`, des blocs SEARCH/REPLACE pour
   `mode = "blocks"`).
4. `./bench.py selftest --task <id>` : le code intact doit **échouer** aux vérifications, et la
   solution de référence les **passer**. Sinon, la tâche ne mesure rien.

Variables utilisables dans les commandes : `{target}`, `{check}`, `{terrain}` (le dossier du
terrain, pour ses propres scripts), `{bench}` (le banc, pour ses aides communes de
`checks/`).

**Tâches aveugles** (`mode = "files"`) : on ne dit pas au modèle quel fichier changer. La
consigne décrit le problème comme un rapport de bug (l'URL, ce que voit l'utilisateur, les
contraintes), sans nom de fichier ni de fonction ; `target` reste le fichier que vise le
contrôle, mais il n'est pas montré. Le modèle répond avec une ligne de chemin avant chaque
groupe de blocs SEARCH/REPLACE, ou avant un fichier entier dans un bloc de code, et peut
modifier plusieurs fichiers ; la solution de référence suit le même format. Ce que le modèle
voit du projet est une option du run, `--project-view` :

- `tree` : la liste des fichiers du projet, sans leur contenu (le plancher) ;
- `full` : tous les fichiers en entier, avant la consigne (il faut un long contexte) ;
- `tools` : rien, mais des outils de recherche (list_files, search_code, read_file,
  find_symbol, callers ; `benchlib/projecttools.py`), 12 appels au plus par tâche.
  Avec `--project-base FICHIER.json`, le modèle reçoit aussi la base de connaissances du
  projet (section 5) : la fiche d'architecture et une phrase par fichier, et un outil
  `read_card` pour lire les autres fiches. Avec `--retry-help`, chaque correction a droit à
  4 appels au moins, même si le premier essai les a tous pris, et le modèle est prévenu
  quand il renvoie les mêmes modifications. Avec `--retry-facts`, il reçoit aussi le code
  autour d'une erreur PHP, le fichier d'une classe manquante et ceux qui la chargent, les
  vraies méthodes d'une classe, et les fiches des fichiers concernés. Avec `--native-tools`,
  les outils sont déclarés au serveur (`tools` de l'API OpenAI) et chaque modèle les appelle
  dans le format appris à l'entraînement : à employer pour comparer des modèles, car certains
  n'écrivent jamais la forme texte du banc.

Deux autres options rapprochent les corrections du travail d'un développeur : `--analysis`
demande quelques phrases (ce qui ne va pas, ce qui va changer) avant les modifications, et
`--cumulative` garde les modifications d'un essai raté, pour que le suivant parte de là.

Les fichiers montrés se choisissent dans `fixture.toml`, au-dessus de ses tables
`[[gates]]` : `project_ext = [".php", ".js"]` et `project_exclude = [".min.", "jquery"]`. Les
résultats relèvent les fichiers modifiés et `found_target` ; avec les outils, aussi les
appels et `read_target`.

## 5. Questions de compréhension (facultatif)

`understanding/questions-monprojet.toml` : des questions comme « où vérifie-t-on le mot de passe
d'un utilisateur à la connexion ? », avec les fichiers qu'une bonne réponse doit citer. Le
modèle reçoit une carte du projet et peut demander à lire quelques fichiers avant de
répondre :

```sh
./understanding/evaluate.py --project terrains/monprojet/fixtures/monprojet/app \
  --questions terrains/monprojet/understanding/questions-monprojet.toml --model NOM
```

Avec un très long contexte, `--maps whole` donne le code même du projet au lieu d'une carte
(PHP, gabarits, scripts et SQL, sans les bibliothèques courantes) ; `--preview` en montre
d'abord la taille, et `--request-timeout 3600` laisse le temps de le lire. Seuls les fichiers PHP
sont notés, sauf si le fichier de questions commence par `score_all_files = true`.

`understanding/project_base.py` garde une analyse du projet, écrite une fois par un modèle : une
fiche par fichier (`build files`, quel que soit le contexte), puis cinq fiches transversales
(`build topics` : architecture, données, serveur, navigateur, parcours), qui demandent un
contexte où tient tout le projet. `status` liste les fiches dont les sources ont changé, et
`build` ne réécrit que celles-là. Un modèle répond ensuite d'après les fiches avec
`evaluate.py --maps base --base FICHIER.json`. Les fiches d'un projet privé sont privées aussi :
gardez-les dans son terrain.

Après un changement du code, `update` remet les fiches à jour sans long contexte : il réécrit
les fiches des fichiers changés, puis donne au modèle chaque fiche transversale et ce qui a
changé, et n'applique que les lignes qu'il demande de remplacer, supprimer ou ajouter. Un
changement de commentaires ou d'espaces ne demande rien au modèle. Une réponse est refusée si
elle nomme quelque chose que le code ne contient pas, laisse un nom que le changement a
supprimé, ou perd ce qu'une ligne dit d'un code que le changement ne touche pas. Le modèle a
droit à un second essai : une ligne qu'il perdrait encore est alors laissée telle quelle, et
toute autre faute laisse la fiche marquée périmée. Ces contrôles ne jugent pas le sens d'une phrase :
relisez de temps en temps les lignes changées (`FICHIER.history.jsonl` les garde avec les
anciennes) ; `undo` annule la dernière mise à jour. Le code que décrivent les fiches est gardé
dans `FICHIER.code.gz`, aussi privé que le projet.

## 6. S'en servir

Les tâches du terrain forment une famille qui porte son nom :

```toml
[profile.monprojet]
families = ["monprojet"]
runs = 3
```

Ne mettez jamais les questions ni les solutions d'un terrain dans des données servant à
entraîner ou affiner un modèle : le terrain ne mesurerait plus rien pour ce modèle.
