# Préparer la machine

*English version: [setup.md](setup.md).*

Tout ce qu'il faut au banc, d'un Linux neuf avec une carte NVIDIA jusqu'au premier résultat.
Écrit sous Ubuntu 26.10 avec une RTX 3060 12 Go ; les autres distributions ont leurs propres
noms de paquets. Versions en service au moment de l'écrire : pilote 620, CUDA 12.4,
llama-swap v273, PHP 8.5, Node 24, Python 3.14.

## 1. Pilote NVIDIA

```sh
sudo ubuntu-drivers install        # installe le pilote recommandé
sudo reboot
nvidia-smi                         # doit montrer la carte, la version du pilote et la VRAM
```

Si `nvidia-smi` répond plus tard *Driver/library version mismatch*, le pilote a été mis à
jour en arrière-plan (les mises à jour automatiques d'Ubuntu le font) : redémarrer.

## 2. CUDA et llama.cpp

llama.cpp est le moteur qui fait tourner les modèles. Le compiler avec CUDA :

```sh
sudo apt install nvidia-cuda-toolkit cmake build-essential git
git clone https://github.com/ggml-org/llama.cpp ~/llama.cpp
cd ~/llama.cpp
cmake -B build -DGGML_CUDA=ON
cmake --build build --config Release -j
mkdir -p ~/.local/bin && ln -sf ~/llama.cpp/build/bin/llama-server ~/.local/bin/
llama-server --version
```

La compilation prend 10 à 30 minutes. Pour mettre à jour : `git pull`, puis les deux lignes
`cmake`.

## 3. llama-swap

llama-swap démarre le bon moteur pour le modèle que demande le banc, et arrête le précédent.
Télécharger le binaire Linux sur sa page de versions
(https://github.com/mostlygeek/llama-swap/releases), le mettre dans `~/.local/bin`, puis
écrire sa configuration : une entrée par modèle, comme dans
[framing.fr.md](framing.fr.md#5-brancher-un-moteur). Partir de l'exemple :

```sh
cp llama-swap.example.yaml llama-swap.yaml     # puis y mettre vos modèles et vos chemins
```

```sh
llama-swap --config ~/llm-bench/llama-swap.yaml --listen 127.0.0.1:8080
```

Le tableau de bord du banc (`./dashboard.py`) démarre et arrête llama-swap lui-même ; la
commande ci-dessus sert aux runs sans tableau.

Pour ajouter, modifier ou retirer une entrée ensuite : `tools/llama-swap-entry.py`
(`list`, `show`, `add`, `edit`, `remove` ; `--dry-run` montre le changement). Il
garde vos commentaires, vérifie le résultat, sauvegarde le fichier précédent dans
`archives/`, et refuse d'écrire quand le tableau est ouvert, car llama-swap redémarrerait le
modèle au milieu d'un run. Tableau ouvert, le déposer pour qu'il passe entre deux runs :

```sh
tools/submit.py --gpu "tools/llama-swap-entry.py add monmodele-q4 --cmd 'llama-server --port \${PORT} -m /modeles/MonModele-Q4_K_M.gguf -c 16384 -fa on'"
```

## 4. Modèles

Les modèles sont des fichiers GGUF, téléchargés sur Hugging Face (dans le navigateur, ou par
`hf download` du paquet `huggingface_hub`).
[framing.fr.md](framing.fr.md#4-choisir-les-modèles-selon-son-matériel) explique lesquels
tiennent sur votre carte, et [framing-prompt.md](framing-prompt.md) fait choisir un assistant
IA avec vous. Gardez-les sur un SSD : un modèle de 20 Go se charge en 10 s environ depuis un
NVMe et 40 s depuis un SATA, contre plusieurs minutes depuis un disque dur.

## 5. Le banc

```sh
sudo apt install python3 python3-textual python3-pyte php-cli php-sqlite3 php-mbstring php-xml php-intl \
                 composer nodejs npm
git clone <ce dépôt> ~/llm-bench && cd ~/llm-bench
(cd fixtures/front && npm install)
fixtures/symfony-skel/setup.sh
./bench.py selftest                 # chaque tâche doit répondre OK
cp profiles.example.toml profiles.toml
```

Python 3.11 ou plus ; le banc lui-même n'a aucune dépendance, `python3-textual` et `python3-pyte` (son terminal) ne servent qu'au
tableau de bord. PHP et Node exécutent les vérifications des tâches : les réponses des
modèles sont exécutées, pas jugées.

Premier run, une fois que llama-swap connaît un modèle :

```sh
./bench.py run --profile smoke --model <nom du modèle dans llama-swap>
./bench.py report
```

## 6. Facultatif : gpu-unlock

Les GeForce RTX 20, 30 et 40 font tourner leurs cœurs tensoriels à mi-vitesse pour les
calculs FP16, BF16 et TF32 ; les mêmes puces vendues en cartes professionnelles, non.
**gpu-unlock** (https://github.com/Zagitta/gpu-unlock, Linux, GPL-2.0) est un module du noyau
qui lève cette limite au démarrage, avant le chargement du pilote NVIDIA, sans pilote modifié
ni flash du firmware.

Ce que ça change ici : la lecture du prompt (prefill), l'entraînement et la génération
d'images vont plus vite ; la vitesse de génération des modèles quantifiés bouge peu, car elle
est limitée par le débit de la mémoire, pas par le calcul. Le banc n'en a pas besoin.

L'installer en suivant son README : il compile un module, et la carte à déverrouiller se
donne sur la ligne de commande du noyau (`gpu_unlock.targets=0000:01:00.0`, l'adresse PCI
qu'affiche `lspci | grep -i nvidia`). Vérifier après redémarrage avec
`lsmod | grep gpu_unlock`. Il agit sur la carte à chaque démarrage : lire sa FAQ d'abord, et
l'utiliser à vos risques. Les RTX 50 ne sont pas prises en charge, et un portable peut perdre
le déverrouillage quand sa carte s'éteint.

## 7. Autres moteurs

Tout serveur doté d'une API compatible OpenAI convient : voir
[framing.fr.md](framing.fr.md#5-brancher-un-moteur). Les moteurs spécialisés pour une carte ou
une famille de modèles (Strata, Betelgeuse…) se branchent de la même façon, comme entrée de
llama-swap.
