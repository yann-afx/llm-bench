# Setting up the machine

*Version française : [setup.fr.md](setup.fr.md).*

Everything the bench needs, from a fresh Linux with an NVIDIA card to a first result. Written
on Ubuntu 26.10 with an RTX 3060 12 GB; other distributions need their own package names.
Versions in use when this was written: driver 620, CUDA toolkit 12.4, llama-swap v273,
PHP 8.5, Node 24, Python 3.14.

## 1. NVIDIA driver

```sh
sudo ubuntu-drivers install        # installs the recommended driver
sudo reboot
nvidia-smi                         # must show the card, the driver version and the VRAM
```

If `nvidia-smi` later says *Driver/library version mismatch*, the driver was updated in the
background (Ubuntu's unattended upgrades do it): reboot.

## 2. CUDA toolkit and llama.cpp

llama.cpp is the engine that runs the models. Build it with CUDA:

```sh
sudo apt install nvidia-cuda-toolkit cmake build-essential git
git clone https://github.com/ggml-org/llama.cpp ~/llama.cpp
cd ~/llama.cpp
cmake -B build -DGGML_CUDA=ON
cmake --build build --config Release -j
mkdir -p ~/.local/bin && ln -sf ~/llama.cpp/build/bin/llama-server ~/.local/bin/
llama-server --version
```

The build takes 10 to 30 minutes. To update later: `git pull`, then the two `cmake` lines
again.

## 3. llama-swap

llama-swap starts the right engine for the model the bench asks for, and stops the previous
one. Download the Linux binary from its releases page
(https://github.com/mostlygeek/llama-swap/releases), put it in `~/.local/bin`, then write its
configuration: one entry per model, as shown in [framing.md](framing.md#5-plugging-in-an-engine).
Start from the example:

```sh
cp llama-swap.example.yaml llama-swap.yaml     # then put your models and paths in it
```

```sh
llama-swap --config ~/llm-bench/llama-swap.yaml --listen 127.0.0.1:8080
```

The bench's dashboard (`./dashboard.py`) starts and stops llama-swap by itself; the command
above is for runs without the dashboard.

To add, change or remove an entry later, use `tools/llama-swap-entry.py` (`list`, `show`,
`add`, `edit`, `remove`; `--dry-run` shows the change). It keeps your comments,
checks the result, saves the previous file in `archives/`, and refuses to write while the
dashboard is open, because llama-swap would restart the model in the middle of a run. With
the dashboard open, queue it so that it runs between two runs:

```sh
tools/submit.py --gpu "tools/llama-swap-entry.py add mymodel-q4 --cmd 'llama-server --port \${PORT} -m /models/MyModel-Q4_K_M.gguf -c 16384 -fa on'"
```

## 4. Models

Models are GGUF files, downloaded from Hugging Face (in the browser, or with `hf download`
from the `huggingface_hub` package). [framing.md](framing.md#4-choosing-models-for-your-hardware)
explains which ones fit your card, and [framing-prompt.md](framing-prompt.md) makes an AI
assistant choose them with you. Keep them on an SSD: a 20 GB model loads in about 10 s from
NVMe and 40 s from SATA, against minutes from a hard disk.

## 5. The bench

```sh
sudo apt install python3 python3-textual python3-pyte php-cli php-sqlite3 php-mbstring php-xml php-intl \
                 composer nodejs npm
git clone <this repository> ~/llm-bench && cd ~/llm-bench
(cd fixtures/front && npm install)
fixtures/symfony-skel/setup.sh
./bench.py selftest                 # every task must say OK
cp profiles.example.toml profiles.toml
```

Python 3.11 or later; the bench itself has no dependency, and `python3-textual` and
`python3-pyte` (its terminal) are only for the dashboard. PHP and Node run the checks of the tasks: the models' answers are executed,
not judged.

First run, once llama-swap knows a model:

```sh
./bench.py run --profile smoke --model <model name in llama-swap>
./bench.py report
```

## 6. Optional: gpu-unlock

GeForce RTX 20, 30 and 40 cards run their tensor cores at half speed for FP16, BF16 and TF32
math; the same chips sold as professional cards do not. **gpu-unlock**
(https://github.com/Zagitta/gpu-unlock, Linux, GPL-2.0) is a kernel module that removes this
limit at boot, before the NVIDIA driver loads, with no patched driver and no firmware flash.

What it changes here: prompt processing (prefill), fine-tuning and image generation get
faster; the generation speed of quantized models changes little, because it is limited by
memory bandwidth, not by computation. It is not required by the bench.

Install it by following its README: it builds a module, and the card to unlock is given on
the kernel command line (`gpu_unlock.targets=0000:01:00.0`, the PCI address shown by
`lspci | grep -i nvidia`). Check after a reboot with `lsmod | grep gpu_unlock`. It touches
the card at every boot: read its FAQ first, and use it at your own risk. RTX 50 cards are not
supported, and laptops may lose the unlock when the GPU powers down.

## 7. Other engines

Any server with an OpenAI-compatible API works: see
[framing.md](framing.md#5-plugging-in-an-engine). Engines specialised for a card or a model
family (Strata, Betelgeuse...) are plugged in the same way, as a llama-swap entry.
