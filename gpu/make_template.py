"""Corrects the template of GPT-OSS, so that Dynamo writes a conversation exactly like vLLM (and like our training).

    python make_template.py models/gpt-oss-20b-trained/chat_template.jinja template.jinja

Dynamo fills in this template by itself. vLLM has its own code for GPT-OSS, and writes some places differently.
With the original template, our trained model got fewer questions right.
"""

import sys

CHANGES = [  # (what it is about, old, new)
    ("every line of a tool's description starts with //", '"// " + tool.description + "\\n"', '"// " + tool.description|replace("\\n", "\\n// ") + "\\n"'),
    ("no comma after a default value", '''                {%- if not loop.last %}
                    {{- ",\\n" }}
                {%- else %}
                    {{- ",\\n" }}
                {%- endif -%}''', '''                {%- if param_spec.default is defined %}
                    {{- "\\n" }}
                {%- else %}
                    {{- ",\\n" }}
                {%- endif -%}'''),
    ("a tool without values", '{{- "() => any;\\n\\n" }}\n        {%- endif -%}\n    {%- endfor %}', '{{- "(_: {\\n}) => any;\\n\\n" }}\n        {%- endif -%}\n    {%- endfor %}'),
    ("the values of a tool call, as the model wrote them", "{{- tool_call.arguments|tojson }}", "{{- tool_call.arguments if tool_call.arguments is string else tool_call.arguments|tojson }}"),
    ("the result of a tool, without extra signs", '''" to=assistant<|channel|>commentary<|message|>" + message.content|tojson + "<|end|>"''', '''"<|channel|>commentary to=assistant<|message|>" + (message.content if message.content is string else message.content|tojson) + "<|end|>"'''),
]

text = open(sys.argv[1]).read()
for about, old, new in CHANGES:
    assert text.count(old) == 1, f"Not found once: {about}"
    text = text.replace(old, new)
open(sys.argv[2], "w").write(text)
print(len(CHANGES), "places corrected")
