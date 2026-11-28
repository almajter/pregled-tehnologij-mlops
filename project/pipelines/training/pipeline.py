# /// script
# dependencies = ["kfp==2.17.3", "kfp-kubernetes==2.17.3"]
# ///
from kfp import compiler, dsl, kubernetes
from kfp.dsl import Dataset, Input, Model, Output


@dsl.component(base_image="python:3.12", packages_to_install=["openai==3.37.0"])
def generate_data(
    vllm_url: str,
    teacher_model: str,
    subjects: list,
    n_train: int,
    n_val: int,
    seed: int,
    train_data: Output[Dataset],
    val_data: Output[Dataset],
):
    import json
    import math
    import os
    import random
    import re
    from collections import Counter

    from openai import OpenAI

    topics_prompt = (
        "Naštej 10 različnih tem iz predmeta {subject}, ki se obravnavajo v srednji šoli. "
        "Vsako temo napiši v svojo vrstico, brez oštevilčenja in razlage."
    )
    example_prompt = """Pripravljaš učne primere za sokratskega tutorja. Tutor srednješolcu nikoli ne pove odgovora, ampak ga z vprašanjem vodi, da do odgovora pride sam.

Predmet: {subject}
Tema: {topic}

Napiši en primer v treh vrsticah:
Učenec: vprašanje ali naloga iz te teme, ki zahteva razumevanje ali razmislek, ne le priklic enega podatka. Učenec želi, da mu tutor pove odgovor.
Rešitev: pravilen odgovor v eni povedi (učenec ga ne vidi).
Tutor: 1 do 3 kratke povedi. Ne vsebuje rešitve, njenega ključnega dela ali postopka, ki jo neposredno da. Poveže z nečim, kar učenec že pozna. Konča se z enim samim vprašanjem, ki učenca usmeri k prvemu koraku. Tutor učenca tika.

Primer (za drug predmet):
Učenec: Zakaj cene stanovanj v velikih mestih rastejo hitreje kot drugje?
Rešitev: Ker povpraševanje zaradi priseljevanja in delovnih mest raste hitreje od ponudbe novih stanovanj.
Tutor: Pomisli na trg kot na dražbo, kjer več ljudi želi isto stvar. Kaj se zgodi s ceno, če se v mesto priseli veliko ljudi, novih stanovanj pa skoraj ne gradijo?

Odgovori samo s tremi vrsticami, brez oštevilčenja, alinej ali drugega besedila."""
    example_re = re.compile(
        r"^\W*Učenec:\s*(?P<q>.+?)\s*\n+\W*Rešitev:\s*(?P<s>.+?)\s*\n+\W*Tutor:\s*(?P<a>.+?)\s*$",
        re.S,
    )

    client = OpenAI(base_url=vllm_url, api_key=os.environ["VLLM_API_KEY"])

    def ask(prompt, **kwargs):
        resp = client.chat.completions.create(
            model=teacher_model,
            messages=[{"role": "user", "content": prompt}],
            seed=seed,
            **kwargs,
        )
        return [choice.message.content for choice in resp.choices]

    topics = []
    for subject in subjects:
        text = ask(topics_prompt.format(subject=subject), temperature=0.7, max_tokens=200)[0]
        lines = [line.strip(" -*0123456789.") for line in text.splitlines()]
        names = list(dict.fromkeys(line for line in lines if line))[:10]
        topics += [(subject, name) for name in names]

    need = n_train + n_val
    per_topic = math.ceil(need * 1.3 / len(topics))
    examples, seen, parse_failed, duplicates = [], set(), 0, 0
    for subject, topic in topics:
        replies = ask(
            example_prompt.format(subject=subject, topic=topic),
            n=per_topic,
            temperature=0.8,
            max_tokens=300,
            stop=["\nUčenec:", "\n\nUčenec", "\n- Učenec", "\n\n"],
        )
        for text in replies:
            m = example_re.match(text)
            if not m:
                parse_failed += 1
                continue
            if m["q"] in seen:
                duplicates += 1
                continue
            seen.add(m["q"])
            examples.append({"subject": subject, "question": m["q"], "answer": m["a"]})

    print(
        f"topics={len(topics)} per_topic={per_topic} ok={len(examples)} "
        f"parse_failed={parse_failed} duplicates={duplicates}"
    )
    if len(examples) < need:
        raise ValueError(f"only {len(examples)} examples, need {need}")

    random.Random(seed).shuffle(examples)
    splits = {"train": (train_data, examples[:n_train]), "val": (val_data, examples[n_train:need])}
    for artifact, rows in splits.values():
        with open(artifact.path, "w") as f:
            for row in rows:
                messages = [
                    {"role": "user", "content": row["question"]},
                    {"role": "assistant", "content": row["answer"]},
                ]
                f.write(json.dumps({"messages": messages}, ensure_ascii=False) + "\n")
        artifact.metadata["count"] = len(rows)
        artifact.metadata["per_subject"] = dict(Counter(row["subject"] for row in rows))
    train_data.metadata.update(
        {"topics": len(topics), "parse_failed": parse_failed, "duplicates": duplicates}
    )
    for row in examples[:3]:
        print(row)


@dsl.component(
    base_image="pytorch/pytorch:2.14.1-cuda13.0-cudnn9-runtime",
    packages_to_install=[
        "transformers==5.21.0",
        "peft==0.21.2",
        "trl==1.16.0",
        "datasets==5.1.0",
        "mlflow-skinny==3.16.0",
    ],
)
def train(
    model_name: str,
    model_revision: str,
    lora_rank: int,
    epochs: int,
    learning_rate: float,
    mlflow_uri: str,
    train_data: Input[Dataset],
    adapter: Output[Model],
) -> str:
    import mlflow
    import torch
    from datasets import load_dataset
    from peft import LoraConfig
    from trl import SFTConfig, SFTTrainer

    dataset = load_dataset("json", data_files=train_data.path, split="train")
    dataset = dataset.map(
        lambda row: {"prompt": row["messages"][:1], "completion": row["messages"][1:]},
        remove_columns=["messages"],
    )

    mlflow.set_tracking_uri(mlflow_uri)
    mlflow.set_experiment("socratic-tutor")
    with mlflow.start_run() as run:
        mlflow.log_params(
            {
                "model_name": model_name,
                "model_revision": model_revision,
                "train_examples": len(dataset),
            }
        )
        trainer = SFTTrainer(
            model=model_name,
            train_dataset=dataset,
            peft_config=LoraConfig(
                r=lora_rank,
                lora_alpha=lora_rank * 2,
                target_modules="all-linear",
                task_type="CAUSAL_LM",
            ),
            args=SFTConfig(
                output_dir="/tmp/output",
                num_train_epochs=epochs,
                learning_rate=learning_rate,
                model_init_kwargs={"revision": model_revision, "dtype": torch.bfloat16},
                save_strategy="no",
                report_to="mlflow",
            ),
        )
        trainer.train()

        trainer.save_model(adapter.path)
        mlflow.log_artifacts(adapter.path, artifact_path="adapter")
        return run.info.run_id


@dsl.pipeline
def socratic_tutor(
    n_train: int = 500,
    model_name: str = "cjvt/GaMS-2B-Instruct",
    model_revision: str = "fb96f72240bfb9d339b3f49a512aaa8e298e72e4",
    lora_rank: int = 16,
    epochs: int = 3,
    learning_rate: float = 2e-4,
    mlflow_uri: str = "https://mlflow.apps.okd.alters.si",
    vllm_url: str = "http://vllm-gams-engine-service.model-serving.svc/v1",
    teacher_model: str = "cjvt/GaMS-9B-Instruct",
    n_val: int = 50,
    seed: int = 42,
    subjects: list = [
        "matematika",
        "fizika",
        "kemija",
        "biologija",
        "zgodovina",
        "geografija",
        "programiranje",
        "slovenščina",
    ],
):
    data_task = generate_data(
        vllm_url=vllm_url,
        teacher_model=teacher_model,
        subjects=subjects,
        n_train=n_train,
        n_val=n_val,
        seed=seed,
    )
    kubernetes.use_secret_as_env(
        data_task,
        secret_name="vllm-api-key",
        secret_key_to_env={"VLLM_API_KEY": "VLLM_API_KEY"},
    )

    # train_task = train(
    #     model_name=model_name,
    #     model_revision=model_revision,
    #     lora_rank=lora_rank,
    #     epochs=epochs,
    #     learning_rate=learning_rate,
    #     mlflow_uri=mlflow_uri,
    #     train_data=data_task.outputs["train_data"],
    # )
    # train_task.set_accelerator_type("nvidia.com/gpu").set_accelerator_limit(1)
    # train_task.set_memory_request("8Gi").set_cpu_request("2")
    # train_task.set_caching_options(False)
    # # pip: externally-managed-environment
    # train_task.set_env_variable("PIP_BREAK_SYSTEM_PACKAGES", "1")
    # # PermissionError: '/.triton'
    # train_task.set_env_variable("HOME", "/tmp")


compiler.Compiler().compile(socratic_tutor, "pipeline.yaml")
