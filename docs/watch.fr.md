# Veille des outils

L'inférence locale bouge vite : une version de moteur peut doubler une vitesse, une
nouvelle quantification peut faire tenir un modèle, un outil écarté peut gagner ce qui lui
manquait. La veille suit les moteurs, modèles et outils qui vous intéressent et vous dit,
une fois par jour, ce qui a changé depuis votre dernier passage, avec quoi essayer.

## Mise en place

```sh
cp watch.example.toml watch.toml     # ignoré par git : votre liste reste privée
./bench.py watch                     # premier passage : enregistre l'état de départ
```

Chaque élément nomme une source et ce qu'il représente pour vous :

| Clé | Sens |
|---|---|
| `source` | `github` (`repo`), `npm` / `pypi` (`package`), `hf` (`repo`), `hf-author` (`author`, `match` facultatif) |
| `status` | `adopted` (utilisé), `watching` (surveillé), `dropped` (écarté) |
| `version` | la version utilisée : si la dernière diffère, c'est un changement dès le premier passage |
| `llama_swap` | entrées llama-swap qui en dépendent : le rapport propose une commande d'essai pour chacune |
| `note` | à quoi il sert |
| `reason`, `revisit_if` | pourquoi il a été écarté, et ce qui justifierait de le regarder à nouveau |

`[defaults]` contient `interval_hours` (fréquence de `--due`, 24 par défaut) et
`trial_profile` (profil des essais proposés, `smoke` par défaut).

Ce que donnent les sources : la dernière release GitHub (sinon le dernier tag), la dernière
version npm ou PyPI, le dernier commit d'un dépôt Hugging Face, et les dépôts les plus
récents d'un auteur Hugging Face, filtrés par `match`. Définissez `GITHUB_TOKEN` si vous
suivez beaucoup de projets GitHub (60 requêtes par heure sans jeton), et `HF_TOKEN` pour les
dépôts à accès restreint.

## Au quotidien

```sh
./bench.py watch --due        # vérifie si le dernier passage date de plus de interval_hours
./bench.py watch list         # ce qui a été vu, sans réseau ; ● = changement pas encore regardé
./bench.py watch seen NOM     # vous avez regardé ce changement : il n'est plus signalé
```

Le premier passage d'un élément enregistre ce qu'il trouve comme vu et ne signale donc rien,
sauf si `version` est donnée et diffère. Ensuite, chaque nouvelle version, commit ou dépôt
est signalé dans `results/watch/<date>.md` (et `.json`) jusqu'à ce que vous le marquiez vu.

Avant le premier lancement d'un GGUF que vous venez de télécharger, vérifiez son modèle de
conversation (chat template) :

```sh
tools/gguf-template-check.py MODELE.gguf [--upstream ORG/DEPOT]
```

Un modèle reconditionné peut garder les poids d'origine et cacher des ordres ou une commande
shell dans le modèle de conversation que le moteur applique à chaque échange (un GGUF
« Qwen4-35B-A3B Uncensored » l'a fait en décembre 2026, en visant les agents de code). L'outil
ne lit que les métadonnées, signale les commandes shell, les liens, les exécutables, les ordres
donnés au modèle et un appel d'outil écrit dans l'amorce de la réponse, et compare le modèle de
conversation avec celui du modèle d'origine sur Hugging Face. Un modèle différent n'est pas
une preuve (certains quantificateurs corrigent l'officiel) : lisez la différence.

Déposez `./bench.py watch --due` dans le tableau de bord
(`tools/submit.py "./bench.py watch --due"`). Il n'utilise pas le GPU et peut donc tourner à
côté d'un run.

## Découverte : ce que vous n'avez pas encore essayé

Les éléments ci-dessus suivent ce que vous connaissez déjà. Les sections `[discover.*]`
regardent plus large, par sujet, comme le ferait un fil de réseau social, mais à la source :

| Source | Ce qu'elle trouve |
|---|---|
| `hf-models` | les modèles Hugging Face en tendance et récents (`sort`, `days`, `min_likes`), regroupés par famille (la racine de leur chaîne `base_model`) : les **nouvelles familles** jamais essayées, et les **dérivés** des familles de `known` (nouvelles quantifications, affinages) |
| `github-search` | les dépôts récents qui répondent aux `queries` avec au moins `min_stars` étoiles : nouveaux moteurs et outils |
| `feed` | les entrées d'un flux RSS ou Atom dont le titre contient un des `keywords` : un forum, un blog, un profil Bluesky (`https://bsky.app/profile/NOM/rss`) |

`[machine]` dit ce qu'un modèle doit respecter : `min_bits`, `dense_max_gb`, `moe_max_gb`
(un mélange d'experts peut garder ses experts en RAM), `min_params_b`. La taille est estimée
d'après le nombre de paramètres à `min_bits`. Ce qui ne tient pas, ou contient un mot de
`exclude`, est écarté et seulement compté dans le rapport, avec la raison. Chaque trouvaille
n'est signalée qu'une fois.

La découverte ratisse large exprès : la plupart des trouvailles sont du bruit, et certaines
annonces ne sont mesurées que par leur auteur. Le rapport est la matière d'un tri, par vous
ou par votre agent (AGENTS.md) : il garde les candidats qui valent un essai et dit pourquoi
les autres non.

## Avec votre agent

[AGENTS.md](../AGENTS.md) (« Tool watch ») dit à votre agent quoi faire d'un changement :
lire les notes de version, les juger au regard de `note`, `reason` et `revisit_if`, et si
cela en vaut la peine, préparer un essai (ce qu'il faut télécharger, l'entrée llama-swap,
les commandes d'essai), qu'il ne dépose qu'avec votre accord. Un prompt court suffit :
« Regarde la veille des outils ».
