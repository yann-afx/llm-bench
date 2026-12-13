# Cadrer un test et choisir les modèles adaptés à son matériel

*English version: [framing.md](framing.md). Pour être guidé pas à pas par un assistant IA,
collez-lui [framing-prompt.md](framing-prompt.md) (le prompt est en anglais, l'assistant
vous répondra en français).*

Un test répond à **une question** : « lequel de ces modèles prendre pour du PHP ? », « la
quantification Q4 suffit-elle face au Q8 ? », « le moteur X va-t-il vraiment plus vite que le
moteur Y sans perdre en qualité ? ». Écrivez d'abord la question : tout le reste en découle.

## 1. Ce que mesure le banc

Chaque tâche donne au modèle un vrai fichier et lui demande une modification, ou lui demande
d'écrire un fichier. La réponse est ensuite **vérifiée en exécutant du code** (scripts PHP et
Node, linters, tests), pas jugée par un autre modèle. Une vérification qui échoue est renvoyée
au modèle, qui peut se corriger (`retries`, 2 par défaut).

Pour chaque tâche et chaque passe, les résultats enregistrent :

| Mesure | Sens |
|---|---|
| réussite | les vérifications passent au bout du compte |
| du premier coup | elles passent dès la première réponse, sans correction |
| tentatives | réponses nécessaires |
| échec | sa raison : `format` (réponse inexploitable), `truncated` (coupée à `max_tokens`), `server` (erreur HTTP), ou la vérification qui a échoué |
| vitesses | lecture du prompt et génération, en jetons/s |

Familles de tâches publiques : `php-edit` (modifier du PHP existant), `php-create` (écrire une
classe Symfony), `front` (JavaScript, jQuery, Vue). `./bench.py list` les montre toutes.

## 2. Le cadre d'un test

| Choix | Ce qu'il faut décider | Conseil |
|---|---|---|
| **Tâches** | `families` ou `tasks` | Toutes pour classer des modèles ; une famille si seul ce langage vous importe. |
| **Passes** | `runs` | 1 pour une première idée, 3 pour des chiffres comparables. Les graines 1, 2, 3 servent : deux modèles reçoivent les mêmes tirages. |
| **Échantillonnage** | `sampling` | `neutral` envoie les mêmes réglages neutres à tous les modèles : comparaison équitable. Sans lui, chaque serveur garde ses propres réglages. |
| **Longueur de réponse** | `max_tokens` | 8192. Un modèle qui « réfléchit » avant de répondre a besoin de plus, ou il faut couper son raisonnement côté serveur (voir §6). |
| **Corrections** | `retries` | 2 par défaut ; la même valeur pour tous les modèles comparés. |
| **Contexte** | côté serveur (`-c` pour llama.cpp) | 16k suffit pour les tâches publiques (prompts sous 2k jetons, plus la réponse et les corrections). |

Changez **une seule chose à la fois**. Pour comparer deux quantifications, gardez le même
moteur, le même contexte, le même échantillonnage et les mêmes tâches. Sinon, les résultats
ne peuvent pas dire ce qui a fait la différence.

## 3. L'écrire en profil

Copiez `profiles.example.toml` en `profiles.toml`. Un profil, c'est le cadre écrit une fois :

```toml
[defaults]
base_url = "http://localhost:8080/v1"
max_tokens = 8192
sampling = "neutral"

[profile.php]
description = "Tâches PHP, trois passes"
families = ["php-edit", "php-create"]
runs = 3

[batch.php-quants]
description = "Q4 contre Q8 en PHP"
steps = [
  { profile = "php", model = "monmodele-q4" },
  { profile = "php", model = "monmodele-q8" },
]
```

```sh
./bench.py profiles                       # ce qui est défini
./bench.py profiles --show php            # la commande complète qu'il donne
./bench.py run --profile php --model monmodele-q4
./bench.py run --profile php --model monmodele-q4 --runs 1   # les options tapées priment
./bench.py batch php-quants               # dépose chaque étape dans le tableau (dashboard.py)
./bench.py report                         # le tableau comparatif
```

Le nom du profil et les options qu'il a données sont enregistrés avec chaque résultat : on
peut relire un résultat plus tard, même si `profiles.toml` a changé entre-temps.

## 4. Choisir les modèles selon son matériel

### Le budget mémoire

Un modèle doit tenir en mémoire avec son contexte (le cache KV) :

- **Modèles denses** (tous les poids servent à chaque jeton) : le fichier entier doit tenir en
  **VRAM**, avec 1 à 2 Go de reste pour un contexte de 16k à 32k. Dès qu'une partie doit aller
  en RAM, la vitesse est divisée par 3 à 10.
- **Modèles à experts** (MoE, par exemple « 35B-A3B » : 35 milliards de poids, 3 milliards
  actifs par jeton) : les experts peuvent rester en **RAM** et seul le reste va sur la carte
  (llama.cpp : `--n-cpu-moe N`, ou `--fit on`). Ce qui doit tenir : **VRAM + RAM ≥ taille du
  fichier + contexte + 3 à 4 Go pour le système**. La vitesse dépend alors du débit de la RAM,
  et reste correcte parce que peu de poids sont lus par jeton.
- **Ne laissez pas le système swapper.** Un modèle qui déborde en swap devient 10 à 30 fois plus
  lent, et ses vitesses ne veulent plus rien dire. Avec llama.cpp, ajoutez `--cache-ram 0` :
  son cache de prompts (8 Go par défaut) peut chasser les poids du modèle hors de la RAM sur
  les longs runs.

### La quantification

La taille du fichier vaut à peu près *milliards de paramètres × bits par poids ÷ 8* Go.

| Quantification | Bits / poids | Usage |
|---|---|---|
| Q8_0 | 8,5 | petits modèles (≤ 14B) quand ils tiennent |
| Q6_K, Q5_K_M | 6,6, 5,7 | bon compromis |
| Q4_K_M, IQ4_XS, MXFP4 | 4,3 à 4,8 | le choix courant pour les gros modèles |
| sous 4 bits (IQ3, Q3, Q2) | 2,5 à 3,5 | seulement si rien d'autre ne tient ; la qualité baisse, à vérifier |

À taille de fichier égale, un gros modèle en Q4 bat en général un plus petit en Q8 ; le banc
est justement là pour le vérifier sur vos tâches.

### Vitesse et durée

Sans raisonnement, une tâche publique prend environ **15 secondes à 35 jetons/s** : une passe
complète (12 tâches) dure 3 à 5 minutes, trois passes 10 à 15 minutes. Un modèle qui réfléchit
d'abord peut prendre dix fois plus.

Sous **10 jetons/s** environ, un banc complet prend des heures. Lancez le profil `smoke` pour
voir si le modèle répond correctement, puis décidez.

### Mesures de référence

RTX 3060 12 Go, 16 Go de RAM, processeur i3, décembre 2026, vitesse de génération médiane
mesurée par le banc (contexte 32k, sans raisonnement) :

| Modèle | Type | Fichier | Moteur | Vitesse |
|---|---|---|---|---|
| gpt-oss-20b MXFP4 | MoE 21B-A3.6B | 12 Go | llama.cpp | 54 t/s |
| Qwen3.6-35B-A3B UD-Q4_K_XL | MoE 35B-A3B | 23 Go | llama.cpp, experts en RAM | 32 t/s |
| Qwen3.5-9B Q8_0 | dense 9B | 9,5 Go | llama.cpp | 34 t/s |
| GLM-4.7-Flash UD-Q5_K_XL | MoE 30B-A3B | 22 Go | llama.cpp, experts en RAM | 22 t/s |
| Gemma-4-12B Q6_K | dense 12B | 9,8 Go | llama.cpp | 16 t/s |

Sur cette machine, les modèles à experts avec environ 3 milliards de poids actifs en 4 ou
5 bits donnent le meilleur équilibre entre qualité et vitesse ; les modèles denses doivent
rester sous 10 Go environ.

## 5. Brancher un moteur

Le banc parle à tout serveur doté d'une **API compatible OpenAI** (`/v1/chat/completions`).
Donnez son adresse dans `base_url` :

| Serveur | `base_url` |
|---|---|
| llama-swap (conseillé) | `http://localhost:8080/v1` |
| `llama-server` de llama.cpp seul | `http://localhost:8080/v1` |
| Ollama | `http://localhost:11434/v1` |
| LM Studio | `http://localhost:1234/v1` |
| vLLM | `http://localhost:8000/v1` |

**llama-swap** est la voie conseillée : il démarre n'importe quel moteur à la demande, d'après
une ligne de commande écrite dans son `config.yaml`, et passe d'un modèle à l'autre par son nom.
Tout programme qui sert l'API OpenAI peut être une entrée (llama.cpp, un de ses dérivés, vLLM,
un moteur maison) :

```yaml
models:
  "monmodele-q4":
    cmd: >
      llama-server --port ${PORT} --cache-ram 0
      -m /modeles/MonModele-Q4_K_M.gguf -c 16384 -fa on
  "monmodele-moteur-maison":
    cmd: /opt/moteur/serve --port ${PORT} --model /modeles/monmodele
    checkEndpoint: /v1/models
```

Avec llama-swap, le banc enregistre aussi la commande exacte du moteur avec chaque résultat.
Les vitesses sont exactes avec llama.cpp et ses dérivés (ils mesurent eux-mêmes leurs temps) ;
avec les autres serveurs, elles sont estimées sur le temps total, prompt compris.

Ne modifiez jamais la configuration de llama-swap pendant un run : llama-swap la recharge et
redémarre le modèle. `tools/llama-swap-entry.py` la modifie sans risque, entre deux runs
(voir [setup.fr.md](setup.fr.md#3-llama-swap)) ; `llama-swap.example.yaml` sert de point de
départ.

## 6. Vérifications avant de croire un résultat

Lancez le profil `smoke` sur chaque nouveau modèle ou moteur et lisez les réponses (dans
`results/`) :

- **Beaucoup d'échecs `truncated`** : le modèle passe tout son budget à réfléchir. Coupez le
  raisonnement côté serveur (llama.cpp : `--reasoning-budget 0` ; certains modèles demandent
  plutôt une option de leur modèle de chat) ou montez `max_tokens`. Vérifiez que le réglage
  marche vraiment : certains moteurs l'ignorent.
- **Échecs `server` (HTTP 400)** : le prompt ne tient pas dans le contexte. Montez `-c`.
- **Noms de fichiers faux, lettres manquantes dans des mots recopiés du prompt** : le moteur
  transmet peut-être au modèle un prompt abîmé. Comparez avec le même modèle sous llama.cpp
  avant d'accuser le modèle.
- **Des vitesses qui chutent en cours de run** : le système swappe. Voir §4.
