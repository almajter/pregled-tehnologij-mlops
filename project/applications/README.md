# Aplikacije

Vsaka mapa s `config.yaml` postane Argo CD aplikacija z imenom mape (ustvari jo ApplicationSet v `bootstrap/03-appset.yaml`).

- `config.yaml` – za Argo CD: namespace in Helm chart
- `values.yaml` – za Helm: values za chart

Kako dodati novo aplikacijo? Nova mapa z obema datotekama, push, Sync v Argo CD.

## Ročno

`seaweedfs` in `mlflow` potrebujeta Secret `seaweedfs-s3-credentials` v `mlops`, ki se pred prvim Sync ustvari ročno:

    oc create secret generic seaweedfs-s3-credentials -n mlops \
      --from-literal=AWS_ACCESS_KEY_ID=$(openssl rand -hex 10) \
      --from-literal=AWS_SECRET_ACCESS_KEY=$(openssl rand -hex 20)

`vllm` potrebuje Secret `vllm-api-key` v `model-serving` (API ključ za klice na `/v1`):

    oc create secret generic vllm-api-key -n model-serving \
      --from-literal=VLLM_API_KEY=$(openssl rand -hex 24)

Pipeline v `kubeflow` kliče vLLM, zato potrebuje kopijo istega ključa (Secret se bere samo iz svojega namespace):

    oc create secret generic vllm-api-key -n kubeflow \
      --from-literal=VLLM_API_KEY=$(oc extract secret/vllm-api-key -n model-serving --keys=VLLM_API_KEY --to=-)

Pipeline bere podatke z `dvc get`, zato potrebuje kopijo ključev za S3 v `kubeflow`:

    oc create secret generic seaweedfs-s3-credentials -n kubeflow \
      --from-literal=AWS_ACCESS_KEY_ID=$(oc extract secret/seaweedfs-s3-credentials -n mlops --keys=AWS_ACCESS_KEY_ID --to=-) \
      --from-literal=AWS_SECRET_ACCESS_KEY=$(oc extract secret/seaweedfs-s3-credentials -n mlops --keys=AWS_SECRET_ACCESS_KEY --to=-)

## Tutor v vLLM

Engine `tutor` v `vllm/values.yaml` streže verzijo modela `socratic-tutor` iz MLflow, zapisano v `models:/socratic-tutor/<verzija>`. Init container adapter prenese ob zagonu poda.

- Nova verzija: v MLflow premakni alias `production` na novo verzijo, isto številko vpiši v `vllm/values.yaml`, commit in Sync.
- GPU: `gams` in `tutor` zasedeta oba time-slicing slota, zato pred zagonom cevovoda `tutor` ugasni, po koncu ga prižgi nazaj. Vmes je `vllm` v Argo CD OutOfSync.

      oc scale deployment/vllm-tutor-deployment-vllm -n model-serving --replicas=0
      oc scale deployment/vllm-tutor-deployment-vllm -n model-serving --replicas=1

