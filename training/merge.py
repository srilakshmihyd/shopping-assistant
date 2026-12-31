"""Puts our trained part (LoRA) inside the model, so it becomes one normal model. Runs on the GPU pod.

    serve/bin/python merge.py models/gpt-oss-20b work/adapter models/gpt-oss-20b-trained

Our part changes only the attention layers. They are stored in 16 bits, so we can just add to them.
The compressed 4-bit part of the model stays exactly the same.
"""

import json
import shutil
import sys
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file, save_file

base, adapter, target = map(Path, sys.argv[1:4])
settings = json.loads((adapter / "adapter_config.json").read_text())
strength = settings["lora_alpha"] / settings["r"]
ours = load_file(adapter / "adapter_model.safetensors")
target.mkdir(parents=True, exist_ok=True)

changed = 0
for path in sorted(base.iterdir()):
    if path.suffix != ".safetensors":
        if path.is_file():
            shutil.copy(path, target)
        continue
    with safe_open(path, "pt") as file:
        about, tensors = file.metadata(), {name: file.get_tensor(name) for name in file.keys()}
    for name in tensors:
        key = "base_model.model." + name.removesuffix(".weight")
        if key + ".lora_A.weight" in ours:
            small, big = ours.pop(key + ".lora_A.weight").float(), ours.pop(key + ".lora_B.weight").float()
            assert tensors[name].dtype == torch.bfloat16, name
            tensors[name] = (tensors[name].float() + strength * big @ small).to(torch.bfloat16).contiguous()
            changed += 1
    save_file(tensors, target / path.name, about)
assert not ours, f"Not used: {list(ours)[:3]}"
print(f"{changed} layers changed")
