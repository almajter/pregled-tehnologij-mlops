# Podatki

Učne primere ustvari GaMS-9B na vLLM, DVC jih verzionira, vsebina je v SeaweedFS (bucket `dvc`).

- `generate.py` – en klic na vLLM, razdeli na `train`/`val`/`test.jsonl`
- `dvc.yaml` – stage `generate`
- `.env.example` – `VLLM_URL` in `VLLM_API_KEY`, kopiraj v `.env`

Ključa za S3 sta v `.dvc/config.local` (ni v gitu):

    dvc remote modify --local seaweedfs access_key_id $(oc extract secret/seaweedfs-s3-credentials -n mlops --keys=AWS_ACCESS_KEY_ID --to=-)
    dvc remote modify --local seaweedfs secret_access_key $(oc extract secret/seaweedfs-s3-credentials -n mlops --keys=AWS_SECRET_ACCESS_KEY --to=-)

Nova verzija podatkov:

    dvc repro
    dvc push
    git add dvc.lock generate.py
    git commit -m "data: ..."
    git tag data-v2
    git push && git push --tags

Obstoječo verzijo dobiš z `dvc pull`.
