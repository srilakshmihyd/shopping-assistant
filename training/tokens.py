"""Turns the examples into tokens, with vLLM's own code. So the training looks exactly like the real use later.
Runs on the GPU pod, in the place of vLLM:   serve/bin/python tokens.py examples.jsonl tokens.jsonl

The model learns only from what the model wrote itself (labels). Everything else has the label -100: "read it, don't learn it".
"""

import json
import sys

from openai_harmony import Conversation, RenderConversationConfig, Role
from vllm.entrypoints.openai.chat_completion.protocol import ChatCompletionToolsParam
from vllm.entrypoints.openai.parser.harmony_utils import (
    _use_legacy_tool_call_headers,
    get_developer_message,
    get_encoding,
    get_system_message,
    parse_chat_inputs_to_harmony_messages,
)

encoding = get_encoding()
START = encoding.encode("<|start|>assistant", allowed_special="all")


def render(conversation):
    """The whole conversation at once: then the lines that depend on other messages are right too (vLLM does the same)."""
    tokens = encoding.render_conversation(Conversation.from_messages(conversation), config=RenderConversationConfig(auto_drop_analysis=False))
    return _use_legacy_tool_call_headers(tokens)  # the form of a tool call that GPT-OSS knows


def turn(messages, tools, today):
    tools = [ChatCompletionToolsParam.model_validate(tool) for tool in tools]
    conversation = [get_system_message(start_date=today), get_developer_message(messages[0]["content"], tools), *parse_chat_inputs_to_harmony_messages(messages[1:])]
    tokens, labels, model_before = [], [], False
    everything = render(conversation)
    for number, message in enumerate(conversation, 1):
        so_far = render(conversation[:number]) if number > 1 else []  # the first message changes when the tools are known
        assert everything[: len(so_far)] == so_far
        piece = so_far[len(tokens) :]
        by_model = message.author.role == Role.ASSISTANT
        assert not (by_model and number < 3)
        if by_model:
            assert piece[: len(START)] == START
        # vLLM writes the first "<|start|>assistant" for the model. The next ones it writes itself.
        skip = 0 if by_model and model_before else len(START) if by_model else len(piece)
        tokens += piece
        labels += [-100] * skip + piece[skip:]
        model_before = by_model
    assert tokens == everything and len(labels) == len(tokens)
    return tokens, labels


if __name__ == "__main__":
    lines = open(sys.argv[1]).read().splitlines()
    tools = json.loads(lines[0])["tools"]
    sizes = []
    with open(sys.argv[2], "w") as file:
        for line in lines[1:]:
            row = json.loads(line)
            tokens, labels = turn(row["messages"], tools, row["today"])
            sizes.append(len(tokens))
            file.write(json.dumps({"part": row["part"], "kind": row["kind"], "input_ids": tokens, "labels": labels}) + "\n")
    print(f"{len(sizes)} examples, tokens: middle {sorted(sizes)[len(sizes) // 2]}, longest {max(sizes)}, together {sum(sizes)}")
