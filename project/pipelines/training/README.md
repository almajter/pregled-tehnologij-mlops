# Učenje

KFP pipeline `socratic-tutor`: `fetch_data` (`dvc get` na `data_rev`) → `train` (LoRA na GaMS-2B) → `evaluate` (osnovni model proti adapterju, sodnik GaMS-9B). Rezultati so v MLflow, eksperiment `socratic-tutor`.

Ob pushu na `main` GitLab CI (mirror na `gitlab.alters.si`, runner v LAN) prevede `pipeline.py` in z `upload.py` naloži novo verzijo, poimenovano po commitu. V KFP UI: Pipelines → `socratic-tutor` → verzija → Create run.

Ročno: `uv run pipeline.py`, nato Upload version (`pipeline.yaml`).

`data_rev` naj bo tag ali commit, ne `main`, ker KFP `fetch_data` predpomni po parametrih.
