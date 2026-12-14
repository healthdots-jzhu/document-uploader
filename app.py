import os
import sys
from pathlib import Path

import aws_cdk as cdk

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from docsvc_common.policy import DocumentTypePolicy  # noqa: E402
from infra.stack import DocumentServiceStack  # noqa: E402

# Fail fast: an invalid document-type policy must never reach AppConfig.
DocumentTypePolicy.model_validate_json((ROOT / "config" / "document-types.json").read_text())

app = cdk.App()
DocumentServiceStack(
    app, "DocumentService",
    env=cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region=os.getenv("CDK_DEFAULT_REGION")),
)
app.synth()

