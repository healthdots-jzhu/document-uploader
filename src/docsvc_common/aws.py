from functools import cache

import boto3
from botocore.config import Config

_RETRIES = {"mode": "standard", "max_attempts": 5}


@cache
def s3_client():
    # SigV4 + virtual-hosted addressing: required for reliable pre-signed URLs in all regions.
    return boto3.client(
        "s3",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, retries=_RETRIES),
    )


@cache
def client(service: str):
    return boto3.client(service, config=Config(retries=_RETRIES))


@cache
def dynamodb_resource():
    return boto3.resource("dynamodb", config=Config(retries=_RETRIES))

