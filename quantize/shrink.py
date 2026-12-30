"""Makes Qwen smaller: from 16 bits per number to 4 (W4A16, with AWQ). Runs on the GPU pod.

    quant/bin/python shrink.py /root/models/qwen3-vl-8b learn.jsonl /root/models/qwen3-vl-8b-4bit

The recipe is the official one for this model (llm-compressor, examples/multimodal_vision/qwen3_vl_example.py).
Our change: while shrinking, the model looks at receipts and not at holiday photos.
The part that sees the picture (visual) and the last layer (lm_head) stay as they are.
"""

import base64
import io
import json
import sys

import torch
from llmcompressor import oneshot
from llmcompressor.modifiers.quantization import QuantizationModifier
from llmcompressor.modifiers.transform.awq import AWQModifier
from PIL import Image
from torch.utils.data import DataLoader
from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

source, receipts, target = sys.argv[1:4]
model = Qwen3VLForConditionalGeneration.from_pretrained(source, dtype="auto")
processor = AutoProcessor.from_pretrained(source)


def prepare(line):
    row = json.loads(line)
    messages = [
        {"role": "system", "content": [{"type": "text", "text": row["system"]}]},
        {"role": "user", "content": [{"type": "text", "text": row["text"]}, {"type": "image"}]},
        {"role": "assistant", "content": [{"type": "text", "text": row["answer"]}]},
    ]
    picture = Image.open(io.BytesIO(base64.b64decode(row["image"])))
    return dict(processor(text=[processor.apply_chat_template(messages, tokenize=False)], images=[picture], return_tensors="pt"))


examples = [prepare(line) for line in open(receipts)]
sizes = sorted(example["input_ids"].shape[1] for example in examples)
print(f"{len(examples)} receipts, tokens: middle {sizes[len(sizes) // 2]}, longest {sizes[-1]}")

oneshot(
    model=model,
    dataset=DataLoader(examples, batch_size=1, collate_fn=lambda batch: batch[0]),
    recipe=[AWQModifier(duo_scaling=False), QuantizationModifier(scheme="W4A16", ignore=["re:.*lm_head", "re:.*visual.*"])],
    num_calibration_samples=len(examples),
    max_seq_length=sizes[-1],
    sequential_targets=["Qwen3VLTextDecoderLayer"],
)
model.save_pretrained(target, save_compressed=True)
processor.save_pretrained(target)
print("SAVED")
