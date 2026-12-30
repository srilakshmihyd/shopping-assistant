"""Fine-tunes GPT-OSS 20b on our examples: SFT with LoRA. Runs on the GPU pod.

    train/bin/python train.py tokens.jsonl adapter

LoRA: the model stays as it is. We only train small extra parts next to its attention layers.
The settings are those of the official recipe (github.com/huggingface/gpt-oss-recipes), unless a comment says something else.
"""

import json
import sys

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, Mxfp4Config, Trainer, TrainingArguments

MODEL = "/root/models/gpt-oss-20b"
PAD = 199999  # <|endoftext|>. It gets no attention and no label


def collate(rows):
    longest = max(len(row["input_ids"]) for row in rows)
    fill = lambda name, value: torch.tensor([row[name] + [value] * (longest - len(row[name])) for row in rows])
    return {"input_ids": fill("input_ids", PAD), "labels": fill("labels", -100), "attention_mask": torch.tensor([[1] * len(row["input_ids"]) + [0] * (longest - len(row["input_ids"])) for row in rows])}


rows = [json.loads(line) for line in open(sys.argv[1])]
train = [row for row in rows if row["part"] == "train"]
check = [row for row in rows if row["part"] == "check"]
if len(sys.argv) > 3:  # a short try
    train, check = train[: int(sys.argv[3])], check[:8]

# The model is stored in a compressed form (4 bits). For the training we open it up to 16 bits.
model = AutoModelForCausalLM.from_pretrained(MODEL, dtype=torch.bfloat16, quantization_config=Mxfp4Config(dequantize=True), attn_implementation="eager", device_map={"": 0}, use_cache=False)
model = get_peft_model(model, LoraConfig(r=8, lora_alpha=16, lora_dropout=0.0, target_modules="all-linear", task_type="CAUSAL_LM"))
model.enable_input_require_grads()
model.print_trainable_parameters()

arguments = TrainingArguments(
    output_dir="/root/work/run",
    learning_rate=2e-4,
    num_train_epochs=2,  # the recipe has 1, with more examples than we have
    per_device_train_batch_size=2,  # 2 x 8 = 16, like the recipe's 4 x 4, but long conversations fit into the memory
    gradient_accumulation_steps=8,
    per_device_eval_batch_size=2,
    gradient_checkpointing=True,
    lr_scheduler_type="cosine",
    warmup_steps=3,
    logging_steps=5,
    eval_strategy="steps",
    eval_steps=25,
    save_strategy="steps",
    save_steps=25,
    bf16=True,
    remove_unused_columns=False,
    report_to=[],
    seed=42,
)
trainer = Trainer(model=model, args=arguments, train_dataset=train, eval_dataset=check, data_collator=collate)
print("BEFORE", trainer.evaluate())
trainer.train()
print("AFTER", trainer.evaluate())
model.save_pretrained(sys.argv[2])
print(f"DONE. Most GPU memory used: {torch.cuda.max_memory_allocated() / 1e9:.0f} GB")
