# /// script
# dependencies = ["kfp==2.17.3"]
# ///
import os

from kfp import Client

client = Client(host="https://ml-pipeline-ui-kubeflow.apps.okd.alters.si")
client.upload_pipeline_version(
    "pipeline.yaml",
    pipeline_version_name=os.environ["CI_COMMIT_SHORT_SHA"],
    pipeline_name="socratic-tutor",
    description=os.environ["CI_COMMIT_TITLE"],
)
