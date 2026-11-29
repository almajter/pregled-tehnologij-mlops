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
    from trl import SFTConfig, SFTTrainer

    files = {"train": train_data.path, "val": val_data.path}
    dataset = load_dataset("json", data_files=files)
    dataset = dataset.map(
        lambda row: {
            "prompt": [{"role": "user", "content": row["question"]}],
            "completion": [{"role": "assistant", "content": row["answer"]}],
        },
        remove_columns=["question", "answer"],
    )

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
        mlflow.log_artifacts(adapter.path, artifact_path="adapter")
        return run.info.run_id


@dsl.pipeline
def socratic_tutor(
    data_rev: str = "f7daa01cb4db348ca3d2fa2b91589bd1d74972bb",
    model_name: str = "cjvt/GaMS-2B-Instruct",
    model_revision: str = "fb96f72240bfb9d339b3f49a512aaa8e298e72e4",
    lora_rank: int = 16,
    epochs: int = 3,
    learning_rate: float = 2e-4,
    mlflow_uri: str = "https://mlflow.apps.okd.alters.si",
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


compiler.Compiler().compile(socratic_tutor, "pipeline.yaml")
