# Cluster monitoring

Vgrajen OKD monitoring in dashboard za vLLM.

- `cluster-monitoring-config.yaml` – vklopi user workload monitoring (`openshift-monitoring`)
- `vllm-dashboard.json` – dashboard "vLLM" za konzolo
- `kustomization.yaml` – iz JSON naredi ConfigMap v `openshift-config-managed` z labelo `console.openshift.io/dashboard`

Metrike vLLM pobira ServiceMonitor iz `vllm/values.yaml` (`serviceMonitor.enabled`). Dashboard je v konzoli pod Observe → Dashboards → vLLM.
