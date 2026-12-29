"""Idempotent S3/MinIO bucket bootstrap script (replaces removed minio/mc image)."""

from __future__ import annotations

import os
import sys
import time
import urllib.request

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError


def wait_for_minio(endpoint: str, timeout_seconds: int = 60) -> None:
    health_url = f"{endpoint.rstrip('/')}/minio/health/live"
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=3) as resp:  # noqa: S310
                if resp.status == 200:
                    print(f"MinIO live at {health_url}")
                    return
        except Exception as exc:
            print(f"Waiting for MinIO ({type(exc).__name__})...")
        time.sleep(2)
    raise RuntimeError(f"MinIO did not become healthy at {health_url} within {timeout_seconds}s")


def main() -> int:
    endpoint = os.environ.get("VLSI_S3_ENDPOINT_URL", "http://minio:9000")
    access_key = os.environ["VLSI_S3_ACCESS_KEY"]
    secret_key = os.environ["VLSI_S3_SECRET_KEY"]
    bucket = os.environ.get("VLSI_S3_BUCKET", "vlsi-studio")
    region = os.environ.get("VLSI_S3_REGION", "us-east-1")

    wait_for_minio(endpoint)
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        use_ssl=endpoint.startswith("https://"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    try:
        client.head_bucket(Bucket=bucket)
        print(f"S3 bucket already exists: {bucket}")
    except ClientError:
        client.create_bucket(Bucket=bucket)
        print(f"Created private S3 bucket: {bucket}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
