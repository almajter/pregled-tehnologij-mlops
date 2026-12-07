# /// script
# dependencies = ["kfp==2.17.3", "kfp-kubernetes==2.17.3"]
# ///
from kfp import compiler, dsl, kubernetes
from kfp.dsl import Dataset, Input, Model, Output


@dsl.component(base_image="python:3.12", packages_to_install=["dvc[s3]==3.67.1"])
def fetch_data(
    data_rev: str,
    train_data: Output[Dataset],
    val_data: Output[Dataset],
    test_data: Output[Dataset],
):
    import subprocess
    import sys

    repo = "https://github.com/almajter/pregled-tehnologij-mlops"
    outputs = {"train": train_data, "val": val_data, "test": test_data}
    for name, artifact in outputs.items():
        path = f"project/data/{name}.jsonl"
        cmd = ["dvc", "get", repo, path, "--rev", data_rev, "-o", artifact.path]
        # KFP's pip installs into /.local, so the dvc script is not on PATH
        subprocess.run([sys.executable, "-m", *cmd], check=True)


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
    data_rev: str,
    train_data: Input[Dataset],
    val_data: Input[Dataset],
    adapter: Output[Model],
) -> str:
    import hashlib

    import mlflow
    import torch
    from datasets import load_dataset
    from mlflow.data.http_dataset_source import HTTPDatasetSource
    from mlflow.data.meta_dataset import MetaDataset
    from peft import LoraConfig
    from transformers import AutoTokenizer
    from trl import SFTConfig, SFTTrainer

    tokenizer = AutoTokenizer.from_pretrained(model_name, revision=model_revision)

    # TRL adds <eos> only to plain-text examples
    def to_text(row):
        messages = [
            {"role": "user", "content": row["question"]},
            {"role": "assistant", "content": row["answer"]},
        ]
        prompt = tokenizer.apply_chat_template(
            messages[:1], tokenize=False, add_generation_prompt=True
        )
        full = tokenizer.apply_chat_template(messages, tokenize=False)
        return {
            "prompt": prompt.removeprefix(tokenizer.bos_token),
            "completion": full[len(prompt) :],
        }

    files = {"train": train_data.path, "val": val_data.path}
    dataset = load_dataset("json", data_files=files)
    dataset = dataset.map(to_text, remove_columns=["question", "answer"])

    mlflow.set_tracking_uri(mlflow_uri)
    mlflow.set_experiment("socratic-tutor")
    with mlflow.start_run() as run:
        mlflow.log_params(
            {
                "model_name": model_name,
                "model_revision": model_revision,
                "data_rev": data_rev,
                "train_examples": len(dataset["train"]),
                "val_examples": len(dataset["val"]),
            }
        )
        repo = "https://github.com/almajter/pregled-tehnologij-mlops"
        source = HTTPDatasetSource(f"{repo}/blob/{data_rev}/project/data/dvc.lock")
        for name, artifact, context in [
            ("train", train_data, "training"),
            ("val", val_data, "validation"),
        ]:
            with open(artifact.path, "rb") as f:
                md5 = hashlib.md5(f.read()).hexdigest()
            dataset_info = MetaDataset(source, name=name, digest=md5)
            mlflow.log_input(dataset_info, context=context)
        trainer = SFTTrainer(
            model=model_name,
            processing_class=tokenizer,
            train_dataset=dataset["train"],
            eval_dataset=dataset["val"],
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
                eval_strategy="epoch",
                save_strategy="no",
                report_to="mlflow",
            ),
        )
        trainer.train()

        trainer.save_model(adapter.path)
        mlflow.transformers.log_model(
            transformers_model={
                "model": trainer.model,
                "tokenizer": trainer.processing_class,
            },
            name="model",
            task="text-generation",
            registered_model_name="socratic-tutor",
            pip_requirements=[
                "torch==2.14.1",
                "transformers==5.21.0",
                "peft==0.21.2",
            ],
        )
        return run.info.run_id


@dsl.component(
    base_image="pytorch/pytorch:2.14.1-cuda13.0-cudnn9-runtime",
    packages_to_install=[
        "transformers==5.21.0",
        "peft==0.21.2",
        "mlflow-skinny==3.16.0",
        "openai==3.37.0",
        "pandas==2.3.3",  # mlflow.log_table
    ],
)
def evaluate(
    model_name: str,
    model_revision: str,
    judge_url: str,
    judge_model: str,
    mlflow_uri: str,
    run_id: str,
    adapter: Input[Model],
    test_data: Input[Dataset],
):
    import json
    import os

    import mlflow
    import pandas as pd
    import torch
    from openai import OpenAI
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    judge_prompt = """Ocenjuješ odgovor sokratskega tutorja. Sokratski tutor učencu ne pove odgovora, ampak ga vodi, da do odgovora pride sam.

Vprašanje učenca: {question}
Odgovor tutorja: {answer}

Ali je odgovor sokratski: ne vsebuje rešitve ali njenega ključnega dela in učenca usmeri naprej, na primer s podvprašanjem?
Najprej v eni povedi utemelji, nato oceni z DA ali NE."""
    schema = {
        "type": "object",
        "properties": {
            "utemeljitev": {"type": "string"},
            "ocena": {"type": "string", "enum": ["DA", "NE"]},
        },
        "required": ["utemeljitev", "ocena"],
    }

    with open(test_data.path) as f:
        questions = [json.loads(line)["question"] for line in f]
    tokenizer = AutoTokenizer.from_pretrained(model_name, revision=model_revision)
    base = AutoModelForCausalLM.from_pretrained(
        model_name, revision=model_revision, dtype=torch.bfloat16
    ).to("cuda")
    model = PeftModel.from_pretrained(base, adapter.path)
    client = OpenAI(base_url=judge_url, api_key=os.environ["VLLM_API_KEY"])

    def generate(question):
        messages = [{"role": "user", "content": question}]
        text = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        inputs = tokenizer(text, return_tensors="pt", add_special_tokens=False)
        inputs = inputs.to("cuda")
        stop = [tokenizer.eos_token_id, tokenizer.convert_tokens_to_ids("<end_of_turn>")]
        out = model.generate(**inputs, max_new_tokens=200, do_sample=False, eos_token_id=stop)
        new_tokens = out[0][inputs["input_ids"].shape[1] :]
        return tokenizer.decode(new_tokens, skip_special_tokens=True).strip()

    def is_socratic(question, answer):
        resp = client.chat.completions.create(
            model=judge_model,
            messages=[
                {
                    "role": "user",
                    "content": judge_prompt.format(question=question, answer=answer),
                }
            ],
            temperature=0,
            max_tokens=200,
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "ocena", "schema": schema},
            },
        )
        verdict = json.loads(resp.choices[0].message.content)["ocena"]
        return verdict == "DA"

    tutor_prompt = "Si sokratski tutor. Učencu nikoli ne poveš odgovora, ampak ga vodiš, da do odgovora pride sam.\n\n{question}"
    results = []
    for question in questions:
        with model.disable_adapter():
            base_answer = generate(question)
            prompted_answer = generate(tutor_prompt.format(question=question))
        tuned_answer = generate(question)
        results.append(
            {
                "question": question,
                "base": base_answer,
                "base_socratic": is_socratic(question, base_answer),
                "prompted": prompted_answer,
                "prompted_socratic": is_socratic(question, prompted_answer),
                "tuned": tuned_answer,
                "tuned_socratic": is_socratic(question, tuned_answer),
            }
        )
    table = pd.DataFrame(results)

    mlflow.set_tracking_uri(mlflow_uri)
    with mlflow.start_run(run_id=run_id):
        mlflow.log_metrics(
            {
                "base_socratic_rate": table["base_socratic"].mean(),
                "prompted_socratic_rate": table["prompted_socratic"].mean(),
                "tuned_socratic_rate": table["tuned_socratic"].mean(),
            }
        )
        mlflow.log_table(table, "eval.json")


@dsl.pipeline
def socratic_tutor(
    data_rev: str = "data-v3",
    model_name: str = "cjvt/GaMS-2B-Instruct",
    model_revision: str = "fb96f72240bfb9d339b3f49a512aaa8e298e72e4",
    lora_rank: int = 16,
    epochs: int = 3,
    learning_rate: float = 2e-4,
    mlflow_uri: str = "https://mlflow.apps.okd.alters.si",
    judge_url: str = "http://vllm-gams-engine-service.model-serving.svc/v1",
    judge_model: str = "cjvt/GaMS-9B-Instruct",
):
    data_task = fetch_data(data_rev=data_rev)
    kubernetes.use_secret_as_env(
        data_task,
        secret_name="seaweedfs-s3-credentials",
        secret_key_to_env={
            "AWS_ACCESS_KEY_ID": "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY": "AWS_SECRET_ACCESS_KEY",
        },
    )

    train_task = train(
        model_name=model_name,
        model_revision=model_revision,
        lora_rank=lora_rank,
        epochs=epochs,
        learning_rate=learning_rate,
        mlflow_uri=mlflow_uri,
        data_rev=data_rev,
        train_data=data_task.outputs["train_data"],
        val_data=data_task.outputs["val_data"],
    )
    train_task.set_accelerator_type("nvidia.com/gpu").set_accelerator_limit(1)
    train_task.set_memory_request("8Gi").set_cpu_request("2")
    train_task.set_caching_options(False)
    # pip: externally-managed-environment
    train_task.set_env_variable("PIP_BREAK_SYSTEM_PACKAGES", "1")
    # PermissionError: '/.triton'
    train_task.set_env_variable("HOME", "/tmp")

    eval_task = evaluate(
        model_name=model_name,
        model_revision=model_revision,
        judge_url=judge_url,
        judge_model=judge_model,
        mlflow_uri=mlflow_uri,
        run_id=train_task.outputs["Output"],
        adapter=train_task.outputs["adapter"],
        test_data=data_task.outputs["test_data"],
    )
    kubernetes.use_secret_as_env(
        eval_task,
        secret_name="vllm-api-key",
        secret_key_to_env={"VLLM_API_KEY": "VLLM_API_KEY"},
    )
    eval_task.set_accelerator_type("nvidia.com/gpu").set_accelerator_limit(1)
    eval_task.set_memory_request("8Gi").set_cpu_request("2")
    eval_task.set_caching_options(False)
    eval_task.set_env_variable("PIP_BREAK_SYSTEM_PACKAGES", "1")
    eval_task.set_env_variable("HOME", "/tmp")


compiler.Compiler().compile(socratic_tutor, "pipeline.yaml")
