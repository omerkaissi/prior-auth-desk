"""AWS Lambda entry point.

The function is invoked directly with IAM authorization. It has no public URL.
The event is `{"operation": ..., "token": ..., "payload": {...}}` and the
response is the same dictionary `Service.handle` returns.

All state lives in DynamoDB. Nothing is kept in process memory or temporary
files between invocations. The clients below are only cached connections.

The log line records the operation, outcome and timing. It never records the
token, the note or any field value.
"""

import json
import os
import time

from referral_desk import aws_settings
from referral_desk.extraction import BedrockExtractor
from referral_desk.offices import TokenRegistry
from referral_desk.service import Service
from referral_desk.store import DynamoStore

_service = None


def build_service():
    import boto3

    # One model request per note and no retry. See aws_settings for how the
    # timeouts fit inside this function's own time limit.
    store = DynamoStore(boto3.client("dynamodb", config=aws_settings.dynamodb_config()), os.environ["DRAFTS_TABLE"])
    extractor = BedrockExtractor(
        boto3.client("bedrock-runtime", config=aws_settings.bedrock_config()), os.environ["BEDROCK_MODEL_ID"]
    )
    return Service(store, extractor, TokenRegistry.from_env())


def handler(event, context):
    global _service
    if _service is None:
        _service = build_service()
    started = time.perf_counter()
    response = _service.handle(event)
    data = response.get("data") if isinstance(response.get("data"), dict) else {}
    print(
        json.dumps(
            {
                "operation": event.get("operation") if isinstance(event, dict) else None,
                "status": response["status"],
                "code": response.get("error", {}).get("code"),
                "office": data.get("office"),
                "draft_id": data.get("draft_id"),
                "ms": round((time.perf_counter() - started) * 1000, 1),
            }
        )
    )
    return response
