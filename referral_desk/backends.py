"""How the local FastAPI server reaches the business logic.

- `LocalBackend` runs `Service` in this process. Offline, no AWS.
- `LambdaBackend` invokes the deployed function with IAM authorization. It is
  built in one place, `ops/live.py`, with invoke-only credentials and a client
  that sends each request once.

Both take the same request dictionary and return the same response dictionary.
A cloud failure surfaces as an error. It is never replaced with local data.
"""

import json


class BackendError(Exception):
    """The backend could not be reached or did not return a usable answer."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class LocalBackend:
    live = False

    def __init__(self, service, extractor_name):
        self._service = service
        self.description = {
            "backend": "local",
            "extractor": extractor_name,
            "live": False,
            "label": f"Offline · local process · {extractor_name}",
        }

    def invoke(self, request):
        return self._service.handle(request)


class LambdaBackend:
    live = True

    def __init__(self, client, function_name, region, model_id=None, run_id=None):
        self._client = client
        self._function = function_name
        # This describes how the server is configured. It is not proof that a
        # model answered: each draft carries the usage Bedrock reported for it.
        self.description = {
            "backend": "lambda",
            "extractor": "amazon-bedrock",
            "live": True,
            "label": f"Live · AWS Lambda in {region} · Amazon Bedrock",
            "model_id": model_id,
            "function": function_name,
            "region": region,
            "run_id": run_id,
        }

    def invoke(self, request):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._client.invoke(
                FunctionName=self._function,
                InvocationType="RequestResponse",
                Payload=json.dumps(request).encode("utf-8"),
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "ClientError")
            raise BackendError("lambda_unavailable", f"AWS rejected the invocation ({code}).") from error
        except BotoCoreError as error:
            raise BackendError("lambda_unreachable", f"AWS could not be reached ({type(error).__name__}).") from error

        raw = response["Payload"].read()
        # An HTTP 200 from Invoke can still carry a crashed function.
        if response.get("FunctionError"):
            raise BackendError("lambda_function_error", "The deployed function failed. See its CloudWatch log.")
        try:
            result = json.loads(raw)
        except (TypeError, ValueError) as error:
            raise BackendError("lambda_bad_response", "The deployed function returned unreadable output.") from error
        if not isinstance(result, dict) or "ok" not in result or "status" not in result:
            raise BackendError("lambda_bad_response", "The deployed function returned an unexpected shape.")
        return result
