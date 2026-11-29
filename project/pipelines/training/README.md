# Učenje

KFP pipeline `socratic-tutor`: `fetch_data` (`dvc get` na `data_rev`) → `train` (LoRA na GaMS-2B) → `evaluate` (osnovni model proti adapterju, sodnik GaMS-9B). Rezultati so v MLflow, eksperiment `socratic-tutor`.

    uv run pipeline.py

V KFP UI: Pipelines → `socratic-tutor` → Upload version (`pipeline.yaml`) → Create run.

`data_rev` naj bo tag ali commit, ne `main`, ker KFP `fetch_data` predpomni po parametrih.
