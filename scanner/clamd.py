docsvc/
├── app.py                      # CDK entry point (validates policy at synth)
├── cdk.json
├── requirements.txt            # CDK + shared libs
├── requirements-dev.txt
├── pytest.ini
├── config/document-types.json  # accepted document types (deployed via AppConfig)
├── infra/                      # CDK constructs
│   ├── __init__.py  common.py  stack.py  storage.py  auth.py  policy_config.py
│   └── pipeline.py  scanner.py  control_api.py  upload_service.py
├── src/
│   ├── .dockerignore  Dockerfile.lambda
│   ├── requirements/{common,lambda,upload,scanner}.txt
│   ├── docsvc_common/          # shared library (Lambda + containers)
│   │   └── __init__.py auth.py aws.py errors.py keys.py logconfig.py models.py
│   │       policy.py repository.py settings.py util.py validation.py
│   ├── control_api/            # __init__.py handler.py
│   ├── pipeline/               # __init__.py dispatcher.py steps.py validator.py deep_validation.py
│   ├── upload_service/         # __init__.py main.py jwt_auth.py limits.py Dockerfile
│   └── scanner/                # __init__.py worker.py clamd.py Dockerfile
│       └── clamav/             # Dockerfile clamd.conf freshclam.conf entrypoint.sh healthcheck.sh
├── clients/docsvc_client.py    # internal SDK (pre-signed channel)
└── tests/                      # conftest.py test_validation.py test_deep_validation.py
                                # test_clamd.py test_repository.py

