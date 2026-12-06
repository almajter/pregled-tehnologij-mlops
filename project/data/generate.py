# /// script
# dependencies = ["openai==3.37.0"]
# ///
import json
import os
import re

from openai import OpenAI

TEACHER_MODEL = "cjvt/GaMS-9B-Instruct"
N, N_TRAIN, N_VAL, BATCH = 650, 500, 50, 200

PROMPT = """Pripravljaš učne primere za sokratskega tutorja. Tutor učencu nikoli ne pove odgovora, ampak ga vodi, da do odgovora pride sam.

Napiši en primer kot JSON z dvema poljema:
question: vprašanje ali naloga, ki zahteva razumevanje ali razmislek, ne le priklic enega podatka.
answer: odgovor tutorja, ki učenca usmeri k pravemu odgovoru, na primer s podvprašanjem, in ne vsebuje rešitve, njenega ključnega dela ali postopka, ki jo neposredno da."""
SCHEMA = {
    "type": "object",
    "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
    "required": ["question", "answer"],
}

client = OpenAI(base_url=os.environ["VLLM_URL"], api_key=os.environ["VLLM_API_KEY"])
examples = {}
while len(examples) < N:
    resp = client.chat.completions.create(
        model=TEACHER_MODEL,
        messages=[{"role": "user", "content": PROMPT}],
        n=BATCH,
        temperature=0.8,
        max_tokens=300,
        response_format={"type": "json_schema", "json_schema": {"name": "example", "schema": SCHEMA}},
    )
    for choice in resp.choices:
        if choice.finish_reason == "stop":
            example = json.loads(choice.message.content)
            examples.setdefault(re.sub(r"\W", "", example["question"].lower()), example)
examples = list(examples.values())[:N]

splits = {
    "train": examples[:N_TRAIN],
    "val": examples[N_TRAIN : N_TRAIN + N_VAL],
    "test": examples[N_TRAIN + N_VAL :],
}
for name, rows in splits.items():
    with open(f"{name}.jsonl", "w") as f:
        f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
